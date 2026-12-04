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


class Pen:
    def __init__(self, key: str):
        self.key = key
        self.holder: Optional[dict] = None
        self.queue: list = []          # {id, label, waiter, absent_until}
        self.writes: list = []
        self.reserved: Optional[str] = None
        self._timer = None

    # ─── internals ────────────────────────────────────────────────────
    def _prune(self):
        now = time.monotonic()
        self.queue = [e for e in self.queue
                      if e["absent_until"] is None or e["absent_until"] > now]
        if self.reserved and not any(e["id"] == self.reserved for e in self.queue):
            self.reserved = None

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
        if self.holder or not self.queue:
            return
        head = self.queue[0]
        if head["waiter"] is not None:
            self._grant(head)
            return
        self.reserved = head["id"]
        delay = max(0.0, head["absent_until"] - time.monotonic())
        self._timer = asyncio.get_running_loop().call_later(delay, self._expire)

    def _expire(self):
        self._timer = None
        if self.holder is None:
            self._advance()
            self._notify()

    def _notify(self):
        st = self.state()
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
        fut = asyncio.get_running_loop().create_future()
        entry["waiter"] = fut
        self._notify()
        try:
            return await asyncio.wait_for(fut, wait)
        except asyncio.TimeoutError:
            if entry in self.queue and entry["waiter"] is fut:
                entry["waiter"] = None
                entry["absent_until"] = time.monotonic() + PEN_KEEP
                self._notify()
            return False
        except asyncio.CancelledError:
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
