"""Many chats per Figma file: a history dir per file, an index.json listing the chats.

    <data>/history/<doc>/index.json      {"current": id|None, "chats": [entry, ...]}  newest first
    <data>/history/<doc>/<chat>.json     one chat's history (written by chat.py)

Times are epoch seconds, like the message stamps in chat.py. This module never imports chat.py.
"""
import json
import os
import re
import secrets
import shutil
import sys
import time
from pathlib import Path

CHAT_RE = re.compile(r"^c[0-9a-f]{8}$")
DOC_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
TITLE_WORDS = 6
TITLE_MAX = 40


def _write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def _read_json(path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def valid_chat(cid):
    return isinstance(cid, str) and CHAT_RE.match(cid) is not None


def new_id(taken=()):
    while True:
        cid = "c" + secrets.token_hex(4)
        if cid not in taken:
            return cid


def title_from(text):
    """First 6 words; over 40 characters it is cut there and ends with …."""
    title = " ".join((text or "").split()[:TITLE_WORDS])
    if len(title) > TITLE_MAX:
        return title[:TITLE_MAX].rstrip() + "…"
    return title


def _entry(cid, title=""):
    now = int(time.time())
    return {"id": cid, "title": title, "created": now, "updated": now,
            "done_at": None, "seen_at": None, "stopped": False, "ok": None}


class Index:
    """The chats of one file. Exactly one live Index per doc: it loads once and save() rewrites
    the whole file, so a second instance would overwrite the first one's changes."""

    def __init__(self, data_dir, doc):
        if not isinstance(doc, str) or not DOC_RE.match(doc):
            raise ValueError(f"bad doc id: {doc!r}")
        self.data_dir = Path(data_dir)
        self.doc = doc
        self.chats = []
        self.current = None
        self._load()
        self.ensure()

    # paths
    @property
    def dir(self):
        return self.data_dir / "history" / self.doc

    @property
    def _index_file(self):
        return self.dir / "index.json"

    @property
    def _legacy_file(self):
        return self.data_dir / "history" / f"{self.doc}.json"

    def history_file(self, cid):
        if not valid_chat(cid):
            raise ValueError(f"bad chat id: {cid!r}")
        return self.dir / f"{cid}.json"

    # storage
    def _load(self):
        data = _read_json(self._index_file, {})
        if not isinstance(data, dict):
            data = {}
        chats = data.get("chats")
        self.chats = [c for c in chats if isinstance(c, dict) and valid_chat(c.get("id"))] \
            if isinstance(chats, list) else []
        cur = data.get("current")
        self.current = cur if self.get(cur) else None

    def save(self):
        try:
            _write_json(self._index_file, {"current": self.current, "chats": self.chats})
            return True
        except OSError as e:
            print(f"[chats] cannot save {self._index_file}: {e!r}", file=sys.stderr, flush=True)
            return False

    # migration of the old single history/<doc>.json
    def ensure(self):
        legacy = self._legacy_file
        if not legacy.exists():
            return
        if self.chats:      # interrupted after the index was written: only the tail is left
            cid = min(self.chats, key=lambda c: c.get("created", 0))["id"]
            if not self.history_file(cid).exists():
                self.dir.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(legacy, self.history_file(cid))
        else:
            cid = next((p.stem for p in sorted(self.dir.glob("c*.json")) if valid_chat(p.stem)), None) \
                if self.dir.is_dir() else None
            cid = cid or new_id()
            data = _read_json(legacy, {})
            self.dir.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(legacy, self.history_file(cid))
            first = next((m for m in (data.get("messages") or []) if isinstance(m, dict)
                          and m.get("from") == "me"), None) if isinstance(data, dict) else None
            e = _entry(cid, title_from(first.get("text", "")) if first else "")
            self.chats = [e]
            self.current = cid
            if not self.save():
                self.chats, self.current = [], None
                return
        self._rename_sessions(cid)
        try:
            legacy.unlink()
        except OSError:
            pass

    def _rename_sessions(self, cid, drop=None):
        """Move the bare-doc session key onto the chat, or (drop=key) forget a deleted chat's key."""
        for f in sorted(self.data_dir.glob("sessions*.json")):
            data = _read_json(f, {})
            if not isinstance(data, dict):
                continue
            if drop:
                if drop not in data:
                    continue
                del data[drop]
            elif self.doc in data:
                sid = data.pop(self.doc)
                data.setdefault(f"{self.doc}:{cid}", sid)
            else:
                continue
            try:
                _write_json(f, data)
            except OSError as e:
                print(f"[chats] cannot save {f.name}: {e!r}", file=sys.stderr, flush=True)

    # chats
    def get(self, cid):
        return next((c for c in self.chats if c["id"] == cid), None) if valid_chat(cid) else None

    def create(self, title=""):
        self.ensure()
        e = _entry(new_id({c["id"] for c in self.chats}), title)
        self.chats.insert(0, e)
        self.current = e["id"]
        self.save()
        return e

    def rename(self, cid, title):
        e = self.get(cid)
        if not e:
            return False
        e["title"] = title
        return self.save()

    def delete(self, cid):
        e = self.get(cid)
        if not e:
            return False
        self.chats.remove(e)
        try:
            self.history_file(cid).unlink()
        except OSError:
            pass
        if self.current == cid:
            self.current = self.chats[0]["id"] if self.chats else None
        self._rename_sessions(None, drop=f"{self.doc}:{cid}")
        self.save()
        return True

    def touch(self, cid, **fields):
        e = self.get(cid)
        if not e:
            return
        e["updated"] = int(time.time())
        e.update({k: v for k, v in fields.items() if k in e and k != "id"})
        self.save()

    def mark_seen(self, cid):
        e = self.get(cid)
        if not e:
            return False
        e["seen_at"] = int(time.time())
        return self.save()

    def set_current(self, cid):
        if self.get(cid):
            self.current = cid
            self.save()
