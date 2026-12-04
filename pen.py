"""A pen per Figma document: one writer at a time, first come first served.

A caller takes the pen with `acquire`, hands it back with `release`. Waiters
queue in order. A waiter whose `acquire` timed out keeps its place for
PEN_KEEP seconds, so a client that polls again is not sent to the back.
"""
import asyncio
import time
from typing import Callable, Optional

PEN_TRY = 75     # seconds a caller should wait for the pen in one try
PEN_KEEP = 30    # seconds a timed-out waiter keeps its place
WRITES_KEEP = 50

PENS: dict = {}
LISTENERS: list = []


def doc_key(doc: str) -> str:
    """The pen of a document, by its docSig (the chat layer's `doc`)."""
    return "doc:" + doc


def doc_of(key: str):
    """The docSig a pen key belongs to, or None for a key that is not a document's."""
    return key[4:] if isinstance(key, str) and key.startswith("doc:") else None


class Pen:
    def __init__(self, key: str):
        self.key = key
        self.holder: Optional[dict] = None
        self.queue: list = []          # {id, label, waiter, absent_until}
        self.writes: list = []
        self.nwrites = 0
        self.reserved: Optional[str] = None
        self._timer = None
        self._last = None              # the state listeners last heard about

    # ─── internals ────────────────────────────────────────────────────
    def _prune(self):
        """Drop expired absent entries. Returns True when the queue changed."""
        now = time.monotonic()
        kept = [e for e in self.queue
                if e["absent_until"] is None or e["absent_until"] > now]
        changed = len(kept) != len(self.queue)
        self.queue = kept
        if self.reserved and not any(e["id"] == self.reserved for e in self.queue):
            self.reserved = None
        return changed

    def _entry(self, who):
        return next((e for e in self.queue if e["id"] == who), None)

    def _grant(self, entry, label=None):
        if entry in self.queue:
            self.queue.remove(entry)
        self.reserved = None
        self.holder = {"id": entry["id"], "label": label or entry["label"],
                       "since": time.time()}
        w = entry["waiter"]
        if w is not None and not w.done():
            w.set_result(True)

    def _advance(self):
        """The pen is free: give it to the head, or keep it for an absent head."""
        if self._timer:
            self._timer.cancel()
            self._timer = None
        self._prune()
        self.reserved = None
        # a head whose waiter is already done (cancelled) has left
        self.queue = [e for e in self.queue
                      if e["waiter"] is None or not e["waiter"].done()]
        if not self.holder and self.queue:
            head = self.queue[0]
            if head["waiter"] is not None:
                self._grant(head)
            else:
                self.reserved = head["id"]
        self._schedule()

    def _schedule(self):
        """One timer, at the earliest expiry of an absent entry."""
        if self._timer:
            self._timer.cancel()
            self._timer = None
        due = [e["absent_until"] for e in self.queue if e["absent_until"] is not None]
        if due:
            delay = max(0.0, min(due) - time.monotonic())
            self._timer = asyncio.get_running_loop().call_later(delay, self._sweep)

    def _sweep(self):
        self._timer = None
        before = self.holder
        changed = self._prune()
        if self.holder is None:
            self._advance()
        else:
            self._schedule()
        if changed or self.holder is not before:
            self._notify()

    def _notify(self):
        st = self.state()
        seen = (st["holder"] and (st["holder"]["id"], st["holder"]["label"]),
                tuple((e["id"], e["label"]) for e in st["queue"]), self.nwrites)
        if seen == self._last:
            return   # nothing a listener can see has changed
        self._last = seen
        for fn in list(LISTENERS):
            try:
                fn(self.key, st)
            except Exception:
                pass

    # ─── API ──────────────────────────────────────────────────────────
    async def acquire(self, who: str, label: str, wait: float) -> bool:
        self._prune()
        if self.holder and self.holder["id"] == who:
            return True
        entry = self._entry(who)
        if self.holder is None and (entry is None and not self.queue
                                    or self.reserved == who):
            if entry is None:
                entry = {"id": who, "label": label, "waiter": None, "absent_until": None}
            self._grant(entry, label)
            self._notify()
            return True
        if entry is None:
            entry = {"id": who, "label": label, "waiter": None, "absent_until": None}
            self.queue.append(entry)
        entry["label"] = label
        entry["absent_until"] = None
        fut = entry["waiter"]
        if fut is None or fut.done():
            fut = asyncio.get_running_loop().create_future()
            entry["waiter"] = fut
            entry["n"] = 0
        entry["n"] += 1   # a second acquire by the same id shares the first one's future
        self._notify()
        try:
            return await asyncio.wait_for(asyncio.shield(fut), wait)
        except asyncio.TimeoutError:
            entry["n"] -= 1
            if self.holder and self.holder["id"] == who:
                if entry["n"] <= 0:
                    self.release(who)   # granted just as the wait ran out: hand it back
                return False
            if entry["n"] <= 0 and entry in self.queue and entry["waiter"] is fut:
                fut.cancel()
                entry["waiter"] = None
                entry["absent_until"] = time.monotonic() + PEN_KEEP
                self._schedule()
                self._notify()
            return False
        except asyncio.CancelledError:
            entry["n"] -= 1
            if entry["n"] <= 0:
                if self.holder and self.holder["id"] == who:
                    self.release(who)   # granted just as the caller left
                self.leave(who)
            raise

    def release(self, who: str) -> bool:
        if not self.holder or self.holder["id"] != who:
            return False
        self.holder = None
        self._advance()
        self._notify()
        return True

    def leave(self, who: str) -> None:
        entry = self._entry(who)
        if entry is None:
            return
        self.queue.remove(entry)
        w = entry["waiter"]
        if w is not None and not w.done():
            w.set_result(False)
        if self.reserved == who:
            self._advance()
        self._notify()

    def wrote(self, who: str) -> None:
        self.writes.append({"id": who, "t": time.time()})
        del self.writes[:-WRITES_KEEP]
        self.nwrites += 1
        self._notify()   # a write changes what a chat's undo can do

    def state(self) -> dict:
        self._prune()
        return {
            "holder": dict(self.holder) if self.holder else None,
            "queue": [{"id": e["id"], "label": e["label"]} for e in self.queue],
            "writes": [dict(w) for w in self.writes],
        }


def get(key: str) -> Pen:
    pen = PENS.get(key)
    if pen is None:
        pen = PENS[key] = Pen(key)
    return pen


def on_change(fn: Callable[[str, dict], None]) -> None:
    LISTENERS.append(fn)


def reset() -> None:
    for pen in PENS.values():
        if pen._timer:
            pen._timer.cancel()
    PENS.clear()
    LISTENERS.clear()
