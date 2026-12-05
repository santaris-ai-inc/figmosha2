"""Chat tests: a Claude Code session per Figma file, driven from the plugin.

Written before the code (TDD). The contract they pin down is in docs/CHAT.md.
Nothing here starts the real Claude Code: chat.CLAUDE_CMD points at
tests/fake_claude.py, which speaks the same stream-json protocol.

    pytest -q tests/test_chat.py
"""

import asyncio
import base64
import contextlib
import json
import os
import re
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import aiohttp
import pytest
from aiohttp.test_utils import TestClient, TestServer

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import bridge  # noqa: E402
import chat    # noqa: E402
import chats   # noqa: E402
import project # noqa: E402

FAKE = Path(__file__).resolve().parent / "fake_claude.py"
PLUGIN = {"Origin": "null"}            # what the plugin UI iframe sends
EVIL = {"Origin": "https://evil.example"}
PNG = base64.b64encode(
    bytes.fromhex("89504e470d0a1a0a0000000d4948445200000001000000010806000000"
                  "1f15c4890000000d49444154789c6360000002000154a24f5d0000000049454e44ae426082")
).decode()


def run(coro):
    return asyncio.run(coro)


@pytest.fixture(autouse=True)
def chat_env(tmp_path, monkeypatch):
    """Fresh chat state, data in a temp dir, the fake claude instead of the real one."""
    chat.reset()
    chat.DATA_DIR = tmp_path / "chat-data"
    chat.WORKDIR = tmp_path / "work"
    chat.WORKDIR.mkdir()
    chat.CLAUDE_CMD = [sys.executable, str(FAKE)]
    chat.STOP_GRACE = 1.0
    chat.HISTORY_LIMIT = 300
    monkeypatch.setattr(chat, "CODEX_CMD", ["definitely-not-codex-xyz"], raising=False)  # claude only
    monkeypatch.setattr(chat, "BREW_DIRS", ())      # never the real /opt/homebrew or /usr/local
    for k in ("CODEX_THREAD_ID", "CODEX_SESSION_ID", "CODEX_CI", "CODEX_HOME"):
        monkeypatch.delenv(k, raising=False)       # the default provider must not follow our shell
    monkeypatch.setenv("FAKE_CLAUDE_LOG", str(tmp_path / "claude.jsonl"))
    yield tmp_path
    chat.reset()


def cur(doc):
    """The live session of the file's current chat (None before it exists)."""
    ix = chat._INDEXES.get(doc)
    return chat.SESSIONS.get((doc, ix.current)) if ix else None


def fresh(doc):
    """A new Session on the file's current chat, loaded from disk (the one in SESSIONS stays)."""
    return chat.Session(doc, chat.current_id(doc))


def hfile(doc):
    """The history file of the file's current chat (the chat is made when there is none)."""
    return chat.index(doc).history_file(chat.current_id(doc))


def skey(doc):
    """The sessions.json key of the file's current chat."""
    return f"{doc}:{chat.current_id(doc)}"


def claude_log(tmp_path):
    f = tmp_path / "claude.jsonl"
    if not f.exists():
        return []
    return [json.loads(x) for x in f.read_text(encoding="utf-8").splitlines() if x.strip()]


def starts(tmp_path):
    return [r for r in claude_log(tmp_path) if r.get("start")]


def stdin_msgs(tmp_path):
    return [r["stdin"] for r in claude_log(tmp_path) if "stdin" in r]


@contextlib.asynccontextmanager
async def bridge_client():
    """The real bridge app on a test server. Closing it must stop every session."""
    c = TestClient(TestServer(bridge.build_app()))
    await c.start_server()
    try:
        yield c
    finally:
        await c.close()


class Tab:
    """A plugin window on one Figma file: says hello, records chat events."""

    def __init__(self, client, doc, name="Banner", answer=False):
        self.client, self.doc, self.name = client, doc, name
        self.answer = answer          # play the plugin: answer every exec with a result
        self.events = []
        self.frames = []
        self.raw = []                 # every other message the bridge sent
        self.ws = None
        self._task = None

    async def __aenter__(self):
        self.ws = await self.client.ws_connect("/plugin", headers=PLUGIN)
        await self.ws.send_str(json.dumps({"type": "hello", "version": "test", "fileKey": None,
                                           "name": self.name, "docSig": self.doc}))
        self._task = asyncio.create_task(self._pump())
        await asyncio.sleep(0.1)
        return self

    async def __aexit__(self, *exc):
        self._task.cancel()
        if not self.ws.closed:
            await self.ws.close()

    async def _pump(self):
        async for msg in self.ws:
            if msg.type != aiohttp.WSMsgType.TEXT:
                continue
            m = json.loads(msg.data)
            if m.get("type") == "ping":
                await self.ws.send_str(json.dumps({"type": "pong"}))
            elif m.get("type") == "chat":
                assert m["doc"] == self.doc
                self.frames.append(m)
                self.events.append(m["event"])
            else:
                self.raw.append(m)
                if self.answer and m.get("type") == "exec":
                    await self.ws.send_str(json.dumps({"id": m["id"], "type": "result", "value": 1}))

    def kinds(self):
        return [e["kind"] for e in self.events]

    def turn_events(self):
        """The turn's events; the list and phase events have their own tests."""
        return [e for e in self.events if e["kind"] not in ("chats", "phase")]


async def until(cond, timeout=8.0, what="condition"):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        v = cond() if not asyncio.iscoroutinefunction(cond) else await cond()
        if v:
            return v
        await asyncio.sleep(0.05)
    raise AssertionError(f"timed out waiting for {what}")


def release(tmp_path):
    """Let a fake's `hold <text>` turn go on (the fakes poll for this file)."""
    (tmp_path / "release").touch()


async def send(c, doc, text="", **extra):
    r = await c.post("/chat/send", json={"doc": doc, "text": text, **extra}, headers=PLUGIN)
    return r.status, await r.json()


async def history(c, doc, turns=False):
    """The chat's history; turn records (from "turn") are left out unless turns=True."""
    r = await c.get("/chat", params={"doc": doc}, headers=PLUGIN)
    assert r.status == 200
    h = await r.json()
    if not turns:
        h["messages"] = [m for m in h["messages"] if m["from"] != "turn"]
    return h


async def idle_with(c, doc, n_claude):
    """Wait until the session is idle and has at least n_claude Claude messages."""
    async def ok():
        h = await history(c, doc)
        mine = [m for m in h["messages"] if m["from"] == "claude"]
        return h if (not h["busy"] and len(mine) >= n_claude) else None
    return await until(ok, what=f"{n_claude} claude message(s) and idle")


# ─── guard and validation ─────────────────────────────────────────────────

def test_chat_routes_refuse_web_pages():
    async def go():
        async with bridge_client() as c:
            assert (await c.get("/chat", params={"doc": "dA"}, headers=EVIL)).status == 403
            assert (await c.post("/chat/send", json={"doc": "dA", "text": "hi"}, headers=EVIL)).status == 403
            assert (await c.post("/chat/stop", json={"doc": "dA"}, headers=EVIL)).status == 403
    run(go())


def test_chat_routes_accept_the_plugin_and_local_clients():
    async def go():
        async with bridge_client() as c:
            assert (await c.get("/chat", params={"doc": "dA"}, headers=PLUGIN)).status == 200
            assert (await c.get("/chat", params={"doc": "dA"})).status == 200
    run(go())


def test_unknown_doc_has_empty_idle_chat():
    async def go():
        async with bridge_client() as c:
            h = await history(c, "dNew")
            assert h["messages"] == [] and h["busy"] is False and h["activity"] == []
    run(go())


@pytest.mark.parametrize("doc", [None, "", "../etc", "a/b", "x" * 200, "d d"])
def test_bad_doc_is_rejected(doc):
    async def go():
        async with bridge_client() as c:
            body = {"text": "hi"} if doc is None else {"doc": doc, "text": "hi"}
            r = await c.post("/chat/send", json=body, headers=PLUGIN)
            assert r.status == 400
            r = await c.get("/chat", params={} if doc is None else {"doc": doc}, headers=PLUGIN)
            assert r.status == 400
    run(go())


def test_empty_message_is_rejected():
    async def go():
        async with bridge_client() as c:
            status, body = await send(c, "dA", "   ")
            assert status == 400 and body["ok"] is False
            assert starts(chat.DATA_DIR.parent) == []   # no claude started for nothing
    run(go())


# ─── one session per file ─────────────────────────────────────────────────

def test_send_stores_my_message_and_claude_reply(chat_env):
    async def go():
        async with bridge_client() as c:
            status, body = await send(c, "dA", "say Привіт, дизайнере")
            assert status == 200 and body["ok"] is True and isinstance(body["id"], int)
            h = await idle_with(c, "dA", 1)
            me, claude = h["messages"][0], h["messages"][-1]
            assert me["from"] == "me" and me["text"] == "say Привіт, дизайнере" and me["id"] == body["id"]
            assert claude["from"] == "claude" and claude["text"] == "Привіт, дизайнере"
            assert claude["id"] > me["id"]
            assert all(isinstance(m["t"], int) for m in h["messages"])
    run(go())


def test_claude_runs_headless_with_bypass_and_streaming(chat_env):
    async def go():
        async with bridge_client() as c:
            await send(c, "dA", "say ok")
            await idle_with(c, "dA", 1)
        argv = starts(chat_env)[0]["argv"]
        assert "-p" in argv
        assert argv[argv.index("--input-format") + 1] == "stream-json"
        assert argv[argv.index("--output-format") + 1] == "stream-json"
        assert "--verbose" in argv
        assert "--include-partial-messages" in argv
        assert "--dangerously-skip-permissions" in argv
        assert "--resume" not in argv          # first ever message: a new session
    run(go())


def test_claude_always_runs_opus_with_medium_effort(chat_env):
    async def go():
        async with bridge_client() as c:
            await send(c, "dA", "say before")
            await idle_with(c, "dA", 1)
        chat.reset()   # restart: the next process resumes the session
        async with bridge_client() as c:
            await send(c, "dA", "say after")
            await idle_with(c, "dA", 2)
        new, resumed = starts(chat_env)
        assert "--resume" in resumed["argv"]
        for argv in (new["argv"], resumed["argv"]):
            assert argv[argv.index("--model") + 1] == "opus"
            assert argv[argv.index("--effort") + 1] == "medium"
    run(go())


def test_session_is_pointed_at_its_own_figma_file(chat_env):
    async def go():
        async with bridge_client() as c:
            async with Tab(c, "dBanner", name="Banner"):
                await send(c, "dBanner", "say ok")
                await idle_with(c, "dBanner", 1)
        s = starts(chat_env)[0]
        assert s["env"]["FIGMOSHA_TARGET"] == "dBanner"   # figmosha.py calls go to this file
        assert s["env"]["FIGMOSHA_AGENT"] == f"chat:{chat.current_id('dBanner')}"        # shown in the file's queue
        assert s["env"]["FIGMOSHA_FILE"] == "Banner"       # the file's name, for Claude to read
        assert Path(s["cwd"]).resolve() == chat.WORKDIR.resolve()
    run(go())


def test_one_process_per_file_stays_alive_between_messages(chat_env):
    async def go():
        async with bridge_client() as c:
            await send(c, "dA", "say one")
            await idle_with(c, "dA", 1)
            await send(c, "dA", "say two")
            await idle_with(c, "dA", 2)
            assert len(starts(chat_env)) == 1
    run(go())


def test_two_files_get_two_separate_sessions(chat_env):
    async def go():
        async with bridge_client() as c:
            await send(c, "dA", "say a")
            await send(c, "dB", "say b")
            ha = await idle_with(c, "dA", 1)
            hb = await idle_with(c, "dB", 1)
            assert [m["text"] for m in ha["messages"]] == ["say a", "a"]
            assert [m["text"] for m in hb["messages"]] == ["say b", "b"]
        s = starts(chat_env)
        assert len(s) == 2
        assert {x["env"]["FIGMOSHA_TARGET"] for x in s} == {"dA", "dB"}
        assert s[0]["session"] != s[1]["session"]
    run(go())


def test_history_and_session_survive_a_bridge_restart(chat_env):
    async def go():
        async with bridge_client() as c:
            await send(c, "dA", "say before")
            await idle_with(c, "dA", 1)
        first = starts(chat_env)[0]["session"]
        chat.reset()   # the bridge process restarts: memory gone, DATA_DIR stays
        async with bridge_client() as c:
            h = await history(c, "dA")
            assert [m["text"] for m in h["messages"]] == ["say before", "before"]
            assert h["session"] == first
            await send(c, "dA", "say after")
            h = await idle_with(c, "dA", 2)
            assert [m["text"] for m in h["messages"]][-1] == "after"
            assert h["messages"][-1]["id"] > h["messages"][1]["id"]   # ids keep counting
        argv = starts(chat_env)[1]["argv"]
        assert argv[argv.index("--resume") + 1] == first
    run(go())


def test_closing_the_bridge_stops_every_claude_process():
    async def go():
        async with bridge_client() as c:
            await send(c, "dA", "say a")
            await send(c, "dB", "say b")
            await idle_with(c, "dA", 1)
            await idle_with(c, "dB", 1)
            procs = [s.proc for s in chat.SESSIONS.values()]
            assert len(procs) == 2
        assert all(p.returncode is not None for p in procs)
    run(go())


def test_history_is_capped():
    async def go():
        chat.HISTORY_LIMIT = 5
        async with bridge_client() as c:
            for i in range(4):
                await send(c, "dA", f"say r{i}")

                async def answered(i=i):
                    h = await history(c, "dA")
                    return h if not h["busy"] and h["messages"][-1]["text"] == f"r{i}" else None
                h = await until(answered, what=f"reply r{i}")
            raw = await history(c, "dA", turns=True)
            assert len(raw["messages"]) == 5                  # 12 written (turn records too), oldest dropped
            assert [m["text"] for m in h["messages"]][-2:] == ["say r3", "r3"]
        chat.reset()
        async with bridge_client() as c:
            assert len((await history(c, "dA", turns=True))["messages"]) == 5   # the file is capped too
    run(go())


# ─── live events to the plugin ────────────────────────────────────────────

def test_events_go_to_the_tab_of_that_file_only():
    async def go():
        async with bridge_client() as c:
            async with Tab(c, "dA") as a, Tab(c, "dB") as b:
                await send(c, "dA", "say hello")
                await idle_with(c, "dA", 1)
                await until(lambda: a.turn_events() and a.turn_events()[-1] == {"kind": "busy", "busy": False},
                            what="busy:false on tab A")
                assert a.turn_events()[0]["kind"] == "message" and a.turn_events()[0]["message"]["from"] == "me"
                assert {"kind": "busy", "busy": True} in a.events
                claude = [e["message"] for e in a.events
                          if e["kind"] == "message" and e["message"]["from"] == "claude"]
                assert [m["text"] for m in claude] == ["hello"]
                assert b.events == []
    run(go())


def test_same_file_in_two_tabs_both_see_the_chat():
    async def go():
        async with bridge_client() as c:
            async with Tab(c, "dA") as t1, Tab(c, "dA") as t2:
                await send(c, "dA", "say both")
                await idle_with(c, "dA", 1)
                for t in (t1, t2):
                    await until(lambda t=t: {"kind": "busy", "busy": False} in t.events)
                    texts = [e["message"]["text"] for e in t.events if e["kind"] == "message"
                             and e["message"]["from"] != "turn"]
                    assert texts == ["say both", "both"]
    run(go())


def test_text_streams_as_deltas_before_the_final_message():
    async def go():
        async with bridge_client() as c:
            async with Tab(c, "dA") as t:
                await send(c, "dA", "stream один два три")
                await idle_with(c, "dA", 1)
                await until(lambda: {"kind": "busy", "busy": False} in t.events)
                deltas = [e["text"] for e in t.events if e["kind"] == "delta"]
                assert "".join(deltas) == "один два три"
                last_delta = max(i for i, e in enumerate(t.events) if e["kind"] == "delta")
                final = next(i for i, e in enumerate(t.events)
                             if e["kind"] == "message" and e["message"]["from"] == "claude")
                assert last_delta < final
    run(go())


def test_tool_calls_show_up_as_activity_while_busy():
    async def go():
        async with bridge_client() as c:
            async with Tab(c, "dA") as t:
                await send(c, "dA", "tool")
                await until(lambda: {"kind": "activity", "text": "Перевіряю файл"} in t.events,
                            what="activity event")
                h = await history(c, "dA")
                if h["busy"]:
                    assert "Перевіряю файл" in [a["text"] for a in h["activity"]]
                h = await idle_with(c, "dA", 1)
                assert h["activity"] == []          # activity is only kept while busy
                assert h["messages"][-1]["text"] == "done"
    run(go())


@pytest.mark.parametrize("block,line", [
    ({"name": "Bash", "input": {"command": "ls -la", "description": "Дивлюсь файли"}}, "Дивлюсь файли"),
    ({"name": "Bash", "input": {"command": "python figmosha.py tree"}}, "Bash: python figmosha.py tree"),
    ({"name": "Read", "input": {"file_path": "C:\\Users\\nerdf\\figmosha2\\AGENTS.md"}}, "Read AGENTS.md"),
    ({"name": "Edit", "input": {"file_path": "/x/y/plugin/ui.html"}}, "Edit ui.html"),
    ({"name": "WebSearch", "input": {"query": "figma auto layout"}}, "WebSearch"),
])
def test_activity_line_for_a_tool_call(block, line):
    assert chat.activity_line({"type": "tool_use", "id": "t", **block}) == line


def test_activity_line_is_short():
    long = {"type": "tool_use", "id": "t", "name": "Bash", "input": {"command": "x" * 500}}
    assert len(chat.activity_line(long)) <= 120


# ─── replies: buttons and questions ───────────────────────────────────────

def test_parse_reply_takes_out_actions_and_questions():
    text = ("Готово, макет зібрано.\n\n"
            "```actions\nЗроби темну тему\nДодай мобільну версію\n```\n"
            "```questions\nЯкий шрифт?\nСкільки кольорів?\n```")
    clean, actions, questions, plan = chat.parse_reply(text)
    assert plan == []
    assert clean == "Готово, макет зібрано."
    assert actions == ["Зроби темну тему", "Додай мобільну версію"]
    assert questions == ["Який шрифт?", "Скільки кольорів?"]


def test_parse_reply_reads_options_after_the_question():
    text = "```questions\nКолір? | Navy — на 9 з 12 кнопок | Sky | Обидва\nШрифт?\n```"
    _, _, questions, _ = chat.parse_reply(text)
    assert questions[0] == {"q": "Колір?", "opts": [{"t": "Navy", "why": "на 9 з 12 кнопок"},
                                                  {"t": "Sky", "why": ""}, {"t": "Обидва", "why": ""}]}
    assert questions[1] == "Шрифт?"                  # a plain line stays the plain string


@pytest.mark.parametrize("line", ["Колір? | Navy", "| a | b", "Колір? |  | ", "Колір?"])
def test_a_question_without_two_options_stays_plain(line):
    assert chat.parse_question(line) == line.strip()


def test_options_are_capped_at_four():
    q = chat.parse_question("Q? | a | b | c | d | e | f")
    assert [o["t"] for o in q["opts"]] == ["a", "b", "c", "d"]


def test_system_prompt_teaches_the_option_format():
    assert "Question? | A | B" in chat.SYSTEM_PROMPT or " | " in chat.SYSTEM_PROMPT
    _, _, qs, _ = chat.parse_reply(chat.SYSTEM_PROMPT.split("for example:\n", 1)[1])
    assert isinstance(qs[0], dict) and len(qs[0]["opts"]) >= 2   # the example in the prompt parses


def test_parse_reply_without_blocks_keeps_text():
    assert chat.parse_reply("Просто текст\n```js\nreturn 1\n```") == \
        ("Просто текст\n```js\nreturn 1\n```", [], [], [])


def test_parse_reply_limits():
    many = "x\n```actions\n" + "\n".join(f"a{i}" for i in range(10)) + "\n```"
    _, actions, _, _ = chat.parse_reply(many)
    assert actions == ["a0", "a1", "a2", "a3"]           # at most 4 buttons


def test_claude_reply_with_buttons_is_stored_with_them():
    async def go():
        async with bridge_client() as c:
            await send(c, "dA", "say Зроблено.\n```actions\nДалі\nСтоп\n```")
            h = await idle_with(c, "dA", 1)
            m = h["messages"][-1]
            assert m["text"] == "Зроблено." and m["actions"] == ["Далі", "Стоп"]
            assert "questions" not in m
    run(go())


def test_answer_to_a_question_is_quoted_and_sent_with_context(chat_env):
    async def go():
        async with bridge_client() as c:
            await send(c, "dA", "say Питаю.\n```questions\nЯкий шрифт?\nЯкий колір?\n```")
            h = await idle_with(c, "dA", 1)
            q = h["messages"][-1]
            assert q["questions"] == ["Який шрифт?", "Який колір?"]
            status, _ = await send(c, "dA", "Синій", answer={"msg": q["id"], "i": 1})
            assert status == 200
            h = await idle_with(c, "dA", 2)
            a = [m for m in h["messages"] if m["from"] == "me"][-1]
            assert a["answer"] == {"msg": q["id"], "i": 1}
            assert a["quote"]["id"] == q["id"] and "Який колір?" in a["quote"]["text"]
        sent = [m for m in stdin_msgs(chat_env) if m["type"] == "user"][-1]
        content = sent["message"]["content"]
        text = content if isinstance(content, str) else " ".join(
            b.get("text", "") for b in content if b["type"] == "text")
        assert "Який колір?" in text and "Синій" in text      # Claude knows what was answered
    run(go())


def test_answer_to_a_missing_question_is_ignored():
    async def go():
        async with bridge_client() as c:
            await send(c, "dA", "say no questions here")
            h = await idle_with(c, "dA", 1)
            await send(c, "dA", "say x", answer={"msg": h["messages"][-1]["id"], "i": 0})
            h = await idle_with(c, "dA", 2)
            assert "answer" not in [m for m in h["messages"] if m["from"] == "me"][-1]
    run(go())


def test_quote_of_an_earlier_message(chat_env):
    async def go():
        async with bridge_client() as c:
            await send(c, "dA", "say Ось варіант із синьою кнопкою")
            h = await idle_with(c, "dA", 1)
            target = h["messages"][-1]
            await send(c, "dA", "say ок", quote=target["id"])
            h = await idle_with(c, "dA", 2)
            mine = [m for m in h["messages"] if m["from"] == "me"][-1]
            assert mine["quote"] == {"id": target["id"], "from": "claude",
                                     "text": "Ось варіант із синьою кнопкою"}
        sent = [m for m in stdin_msgs(chat_env) if m["type"] == "user"][-1]
        assert "Ось варіант із синьою кнопкою" in json.dumps(sent, ensure_ascii=False)
    run(go())


# ─── images ───────────────────────────────────────────────────────────────

def test_pasted_image_is_saved_shown_and_sent_to_claude(chat_env):
    async def go():
        async with bridge_client() as c:
            status, body = await send(c, "dA", "say бачу", images=[f"data:image/png;base64,{PNG}"])
            assert status == 200
            h = await idle_with(c, "dA", 1)
            me = h["messages"][0]
            assert len(me["images"]) == 1
            url = me["images"][0]
            assert url.startswith("/chat/uploads/")
            r = await c.get(url, headers=PLUGIN)
            assert r.status == 200 and await r.read() == base64.b64decode(PNG)
        sent = [m for m in stdin_msgs(chat_env) if m["type"] == "user"][0]
        blocks = sent["message"]["content"]
        img = [b for b in blocks if b["type"] == "image"]
        assert img and img[0]["source"] == {"type": "base64", "media_type": "image/png", "data": PNG}
        assert any(b["type"] == "text" and b["text"] == "say бачу" for b in blocks)
    run(go())


def test_image_only_message_is_allowed():
    async def go():
        async with bridge_client() as c:
            status, _ = await send(c, "dA", "", images=[f"data:image/png;base64,{PNG}"])
            assert status == 200
            h = await idle_with(c, "dA", 1)
            assert h["messages"][0]["images"]
    run(go())


def test_bad_images_are_dropped():
    async def go():
        async with bridge_client() as c:
            status, _ = await send(c, "dA", "say ok", images=[
                "https://example.com/x.png", "data:text/html;base64,PGgxPg==",
                "data:image/png;base64,@@@"])
            assert status == 200
            h = await idle_with(c, "dA", 1)
            assert "images" not in h["messages"][0]
    run(go())


def test_uploads_cannot_escape_their_folder():
    async def go():
        async with bridge_client() as c:
            for p in ("/chat/uploads/..%2f..%2fbridge.py", "/chat/uploads/../bridge.py"):
                r = await c.get(p, headers=PLUGIN)
                assert r.status in (400, 403, 404)
    run(go())


# ─── busy, queue, stop, crash ─────────────────────────────────────────────

def test_messages_sent_while_busy_are_answered_in_order(chat_env):
    async def go():
        async with bridge_client() as c:
            await send(c, "dA", "hold перша")
            await until(lambda: cur("dA").sent, what="hold reached claude")
            await send(c, "dA", "say друга")
            release(chat_env)
            h = await idle_with(c, "dA", 2)
            assert [m["text"] for m in h["messages"] if m["from"] == "claude"] == ["перша", "друга"]
            assert len(starts(chat_env)) == 1
    run(go())


def test_stop_interrupts_the_turn_without_a_chat_line(chat_env):
    async def go():
        async with bridge_client() as c:
            async with Tab(c, "dA") as t:
                await send(c, "dA", "slow")
                await until(lambda: any(e["kind"] == "message" and e["message"]["text"] == "starting"
                                        for e in t.events), what="starting")
                r = await c.post("/chat/stop", json={"doc": "dA"}, headers=PLUGIN)
                assert r.status == 200
                h = await idle_with(c, "dA", 1)
                assert [m["text"] for m in h["messages"]] == ["slow", "starting"]   # no line for Stop
                await until(lambda: t.turn_events()[-1] == {"kind": "busy", "busy": False})
            assert any(m["type"] == "control_request" and m["request"]["subtype"] == "interrupt"
                       for m in stdin_msgs(chat_env))
            await send(c, "dA", "say still here")
            h = await idle_with(c, "dA", 2)
            assert h["messages"][-1]["text"] == "still here"
            assert len(starts(chat_env)) == 1                # the same process carried on
    run(go())


def test_stop_kills_a_session_that_ignores_the_interrupt(chat_env):
    async def go():
        async with bridge_client() as c:
            await send(c, "dA", "hang")
            await until(lambda: any(m.get("message", {}).get("content") == "hang"
                                    for m in stdin_msgs(chat_env)), what="hang reached claude")
            t0 = time.monotonic()
            await c.post("/chat/stop", json={"doc": "dA"}, headers=PLUGIN)
            await until(lambda: not cur("dA").busy, timeout=chat.STOP_GRACE + 4)
            assert time.monotonic() - t0 < chat.STOP_GRACE + 4
            await send(c, "dA", "say back")
            h = await idle_with(c, "dA", 1)
            assert h["messages"][-1]["text"] == "back"
        s = starts(chat_env)
        assert len(s) == 2
        assert s[1]["argv"][s[1]["argv"].index("--resume") + 1] == s[0]["session"]
    run(go())


def test_stop_when_idle_is_harmless():
    async def go():
        async with bridge_client() as c:
            r = await c.post("/chat/stop", json={"doc": "dA"}, headers=PLUGIN)
            assert r.status == 200
            assert (await history(c, "dA"))["messages"] == []
    run(go())


def test_a_crash_is_reported_and_the_next_message_resumes(chat_env):
    async def go():
        async with bridge_client() as c:
            await send(c, "dA", "say first")
            await idle_with(c, "dA", 1)
            await send(c, "dA", "crash")

            async def errored():
                h = await history(c, "dA")
                errs = [m for m in h["messages"] if m["from"] == "system" and m.get("error")]
                return h if errs and not h["busy"] else None
            h = await until(errored, what="error message")
            err = [m for m in h["messages"] if m["from"] == "system"][-1]
            assert "boom" in err["text"]
            await send(c, "dA", "say recovered")
            h = await idle_with(c, "dA", 2)
            assert h["messages"][-1]["text"] == "recovered"
        s = starts(chat_env)
        assert len(s) == 2
        assert s[1]["argv"][s[1]["argv"].index("--resume") + 1] == s[0]["session"]
    run(go())


# ─── turn records and error kinds ─────────────────────────────────────────

def test_turn_record_lists_the_steps(chat_env):
    async def go():
        async with bridge_client() as c:
            await send(c, "dA", "tools")
            await idle_with(c, "dA", 1)
            m = (await history(c, "dA", turns=True))["messages"][-1]
            assert m["from"] == "turn"
            assert [s["k"] for s in m["steps"]] == ["done", "done"]
            assert m["end"] == "done" and m["ms"] >= 0
            assert all(s["ms"] >= 0 and s["text"] for s in m["steps"])
    run(go())


def test_turn_record_after_stop(chat_env):
    async def go():
        async with bridge_client() as c:
            await send(c, "dA", "toolslow")
            await until(lambda: cur("dA").rec and cur("dA").rec["steps"], what="a tool step")
            await c.post("/chat/stop", json={"doc": "dA"}, headers=PLUGIN)
            await until(lambda: not cur("dA").busy, what="idle")
            m = (await history(c, "dA", turns=True))["messages"][-1]
            assert m["from"] == "turn" and m["end"] == "stopped"
            assert [s["k"] for s in m["steps"]] == ["done", "stopped"]
    run(go())


def test_error_messages_carry_their_kind(chat_env):
    async def go():
        async with bridge_client() as c:
            await send(c, "dA", "apierr rate_limit Claude AI usage limit reached|resets 2pm")
            async def done():
                h = await history(c, "dA", turns=True)
                return h if not h["busy"] and any(m["from"] == "turn" for m in h["messages"]) else None
            h = await until(done, what="turn over")
            err = [m for m in h["messages"] if m["from"] == "system"][-1]
            assert err["kind"] == "rate_limit" and err["until"] == "14:00"
            assert h["messages"][-1]["end"] == "error"
            assert h["messages"][-1]["steps"][-1]["k"] == "error"
    run(go())


def test_crash_message_kind_is_died(chat_env):
    async def go():
        async with bridge_client() as c:
            await send(c, "dA", "crash")
            async def done():
                h = await history(c, "dA", turns=True)
                return h if not h["busy"] and any(m["from"] == "turn" for m in h["messages"]) else None
            h = await until(done, what="turn over")
            err = [m for m in h["messages"] if m["from"] == "system"][-1]
            assert err["kind"] == "died" and "until" not in err
    run(go())


@pytest.mark.parametrize("raw,want", [("resets 2pm", "14:00"), ("resets at 9:30 am", "09:30"),
                                      ("resets 12am", "00:00"), ("resets 14:05", "14:05"), ("soon", None)])
def test_limit_reset_time_is_24_hour(raw, want):
    assert chat.reset_until(raw) == want


def test_missing_claude_binary_is_a_clear_error():
    async def go():
        chat.CLAUDE_CMD = ["definitely-not-claude-xyz"]
        async with bridge_client() as c:
            status, _ = await send(c, "dA", "hi")
            assert status == 200

            async def errored():
                h = await history(c, "dA")
                return h if any(m.get("error") for m in h["messages"]) and not h["busy"] else None
            h = await until(errored, what="error message")
            assert "claude" in [m for m in h["messages"] if m.get("error")][-1]["text"].lower()
    run(go())


def test_status_shows_chat_busy_per_file():
    async def go():
        async with bridge_client() as c:
            async with Tab(c, "dA"):
                await send(c, "dA", "slow")
                await until(lambda: cur("dA") and cur("dA").busy)
                st = await (await c.get("/status")).json()
                f = next(x for x in st["files"] if x["doc"] == "dA")
                assert f["chat"] == {"busy": True}
                await c.post("/chat/stop", json={"doc": "dA"}, headers=PLUGIN)
    run(go())


# ─── slash commands ───────────────────────────────────────────────────────

def user_texts(tmp_path):
    out = []
    for m in stdin_msgs(tmp_path):
        if m["type"] != "user":
            continue
        c = m["message"]["content"]
        out.append(c if isinstance(c, str) else "\n".join(b.get("text", "") for b in c if b.get("type") == "text"))
    return out


async def idle_with_system(c, doc, n):
    async def ok():
        h = await history(c, doc)
        sys_ = [m for m in h["messages"] if m["from"] == "system"]
        return h if (not h["busy"] and len(sys_) >= n) else None
    return await until(ok, what=f"{n} system message(s) and idle")


def names(cmds):
    return [x["name"] for x in cmds]


def test_commands_have_a_fallback_before_claude_ever_ran():
    async def go():
        async with bridge_client() as c:
            h = await history(c, "dNew")
            assert {"clear", "compact", "context"} <= set(names(h["commands"]))
    run(go())


def test_commands_come_from_claude_init_and_survive_a_restart(chat_env):
    async def go():
        async with bridge_client() as c:
            async with Tab(c, "dA") as t:
                await send(c, "dA", "say hi")
                await idle_with(c, "dA", 1)
                h = await history(c, "dA")
                got = {x["name"]: x for x in h["commands"]}
                assert "review-it" in got                       # a project skill from init
                assert got["review-it"]["description"] == "A project skill"
                assert got["review-it"]["hint"] == "[target]"
                assert got["clear"]["aliases"] == ["reset", "new"]
                assert not any(" " in n for n in got)           # an MCP prompt with spaces cannot be typed
                await until(lambda: any(e["kind"] == "commands" for e in t.events), what="commands event")
        chat.reset()
        async with bridge_client() as c:
            assert "review-it" in names((await history(c, "dB"))["commands"])
    run(go())


def test_chat_load_over_the_plugin_socket_carries_the_commands():
    async def go():
        async with bridge_client() as c:
            async with Tab(c, "dA") as t:
                await t.ws.send_str(json.dumps({"type": "chat-load"}))
                ev = await until(lambda: next((e for e in t.events if e["kind"] == "history"), None),
                                 what="history event")
                assert "clear" in names(ev["commands"])
    run(go())


def test_clear_starts_a_new_session_and_keeps_the_history(chat_env):
    async def go():
        async with bridge_client() as c:
            await send(c, "dA", "say before")
            await idle_with(c, "dA", 1)
            old = cur("dA").proc
            status, body = await send(c, "dA", "/clear")
            assert status == 200 and body["ok"]
            h = await idle_with_system(c, "dA", 1)
            assert [m["text"] for m in h["messages"]][:3] == ["say before", "before", "/clear"]
            note = h["messages"][-1]
            assert note["from"] == "system" and not note.get("error")
            assert h["session"] is None
            assert skey("dA") not in json.loads((chat.DATA_DIR / "sessions.json").read_text(encoding="utf-8"))
            assert old.returncode is not None                    # the old process is gone
            await send(c, "dA", "say after")
            h = await idle_with(c, "dA", 2)
            assert h["messages"][-1]["text"] == "after"
        assert "/clear" not in user_texts(chat_env)              # the bridge handled it
        s = starts(chat_env)
        assert len(s) == 2 and "--resume" not in s[1]["argv"]
        assert s[1]["session"] != s[0]["session"]
    run(go())


@pytest.mark.parametrize("alias", ["/reset", "/new"])
def test_clear_aliases(chat_env, alias):
    async def go():
        async with bridge_client() as c:
            await send(c, "dA", "say x")
            await idle_with(c, "dA", 1)
            await send(c, "dA", alias)
            h = await idle_with_system(c, "dA", 1)
            assert h["session"] is None
    run(go())


def test_clear_sent_while_busy_waits_for_the_turn(chat_env):
    async def go():
        async with bridge_client() as c:
            await send(c, "dA", "hold перша")
            await until(lambda: cur("dA").sent, what="hold reached claude")
            await send(c, "dA", "/clear")
            await send(c, "dA", "say друга")
            release(chat_env)
            h = await idle_with(c, "dA", 2)
            seq = [m["from"] for m in h["messages"] if m["from"] != "me"]
            assert seq == ["claude", "system", "claude"]            # in the order they were sent
            assert h["messages"][-1]["text"] == "друга"
        s = starts(chat_env)
        assert len(s) == 2 and "--resume" not in s[1]["argv"]
    run(go())


def test_clear_with_no_session_yet_is_harmless(chat_env):
    async def go():
        async with bridge_client() as c:
            await send(c, "dA", "/clear")
            h = await idle_with_system(c, "dA", 1)
            assert not h["messages"][-1].get("error")
        assert starts(chat_env) == []
    run(go())


def test_compact_goes_to_claude_and_is_reported(chat_env):
    async def go():
        async with bridge_client() as c:
            async with Tab(c, "dA") as t:
                await send(c, "dA", "say a")
                await idle_with(c, "dA", 1)
                await send(c, "dA", "/compact")
                h = await idle_with_system(c, "dA", 1)
                note = h["messages"][-1]
                assert note["from"] == "system" and not note.get("error")
                assert any(e["kind"] == "activity" for e in t.events)   # a line while it compacts
        assert user_texts(chat_env)[-1] == "/compact"
        assert len(starts(chat_env)) == 1
    run(go())


def test_a_known_command_goes_to_claude_as_is_even_with_a_quote(chat_env):
    async def go():
        async with bridge_client() as c:
            await send(c, "dA", "say a")
            await idle_with(c, "dA", 1)
            await send(c, "dA", "/review-it src", quote=2)
            await idle_with(c, "dA", 2)
        assert user_texts(chat_env)[-1] == "/review-it src"
    run(go())


@pytest.mark.parametrize("text", ["/nope", "/nope with args"])
def test_unknown_command_gets_a_clear_system_message(chat_env, text):
    async def go():
        async with bridge_client() as c:
            await send(c, "dA", "say a")
            await idle_with(c, "dA", 1)
            status, _ = await send(c, "dA", text)
            assert status == 200
            h = await idle_with_system(c, "dA", 1)
            assert h["messages"][-2]["text"] == text
            assert "/nope" in h["messages"][-1]["text"] and h["busy"] is False
        assert text not in user_texts(chat_env)
    run(go())


@pytest.mark.parametrize("cmd", ["/help", "/exit", "/resume", "/login"])
def test_terminal_only_commands_are_not_sent(chat_env, cmd):
    async def go():
        async with bridge_client() as c:
            await send(c, "dA", cmd)
            h = await idle_with_system(c, "dA", 1)
            assert cmd in h["messages"][-1]["text"]
        assert starts(chat_env) == []
    run(go())


@pytest.mark.parametrize("cmd", ["/model sonnet", "/effort high", "/fast on"])
def test_model_commands_are_locked_to_opus_medium(chat_env, cmd):
    async def go():
        async with bridge_client() as c:
            await send(c, "dA", cmd)
            h = await idle_with_system(c, "dA", 1)
            assert "налаштуван" in h["messages"][-1]["text"] and h["busy"] is False
        assert starts(chat_env) == []
    run(go())


def test_model_commands_are_not_offered():
    names = {c["name"] for c in chat.commands()}
    assert not names & {"model", "effort", "fast"}
    chat._merge_commands(["model", "effort", "fast", "compact"])
    names = {c["name"] for c in chat.commands()}
    assert "compact" in names and not names & {"model", "effort", "fast"}


@pytest.mark.parametrize("text", ["/tmp/shot.png що тут", "/ просто риска", "//comment"])
def test_text_that_only_starts_with_a_slash_is_a_normal_message(chat_env, text):
    async def go():
        async with bridge_client() as c:
            await send(c, "dA", "say a")
            await idle_with(c, "dA", 1)
            await send(c, "dA", text)
            await idle_with(c, "dA", 2)
        assert user_texts(chat_env)[-1] == text
    run(go())


# ─── language: Ukrainian or English, from the plugin settings ────────────

def prompt_of(start):
    argv = start["argv"]
    return argv[argv.index("--append-system-prompt") + 1]


def test_default_language_is_ukrainian(chat_env):
    async def go():
        async with bridge_client() as c:
            await send(c, "dA", "say a")
            await idle_with(c, "dA", 1)
            h = await history(c, "dA")
            assert h["lang"] == "uk"
        p = prompt_of(starts(chat_env)[0])
        assert "Reply in Ukrainian" in p and "English" not in p
    run(go())


def test_lang_reaches_claude_instructions(chat_env):
    async def go():
        async with bridge_client() as c:
            await send(c, "dA", "say a", lang="en")
            await idle_with(c, "dA", 1)
        assert "Reply in English" in prompt_of(starts(chat_env)[0])
    run(go())


def test_language_change_restarts_claude_and_keeps_the_session(chat_env):
    async def go():
        async with bridge_client() as c:
            await send(c, "dA", "say a")
            await idle_with(c, "dA", 1)
            await send(c, "dA", "say b")          # no lang: the stored one stays
            await idle_with(c, "dA", 2)
            assert len(starts(chat_env)) == 1
            await send(c, "dA", "say c", lang="en")
            h = await idle_with(c, "dA", 3)
            assert h["messages"][-1]["text"] == "c"
            assert not [m for m in h["messages"] if m["from"] == "system"]
        first, second = starts(chat_env)
        assert "Reply in Ukrainian" in prompt_of(first)
        assert "Reply in English" in prompt_of(second)
        assert second["argv"][second["argv"].index("--resume") + 1] == first["session"]
    run(go())


def _blocks(msg):
    c = msg["message"]["content"]
    return [c] if isinstance(c, str) else [b.get("text", "") for b in c if b.get("type") == "text"]


def test_language_change_tells_claude_once(chat_env):
    """--resume keeps the old talk, and Claude follows its language over a one-line
    system prompt. So the first message after a switch carries a note too, once."""
    async def go():
        async with bridge_client() as c:
            await send(c, "dA", "say a")
            await idle_with(c, "dA", 1)
            await send(c, "dA", "say b", lang="en")
            h = await idle_with(c, "dA", 2)
            assert h["messages"][-1]["text"] == "b"
            assert [m["text"] for m in h["messages"] if m["from"] == "me"] == ["say a", "say b"]
            await send(c, "dA", "say c")
            await idle_with(c, "dA", 3)
            await send(c, "dA", "say d", lang="uk")
            await idle_with(c, "dA", 4)
        a, b, cc, d = stdin_msgs(chat_env)
        assert not [x for x in _blocks(a) if "language" in x or "Мову" in x]
        assert any("Reply in English" in x for x in _blocks(b)), _blocks(b)
        assert not [x for x in _blocks(cc) if "language" in x], "the note is sent once"
        assert any("українською" in x for x in _blocks(d)), _blocks(d)
    run(go())


def test_language_note_skips_a_fresh_chat(chat_env):
    async def go():
        async with bridge_client() as c:
            await send(c, "dA", "say a", lang="en")      # nothing said yet: the system prompt is enough
            await idle_with(c, "dA", 1)
            await send(c, "dA", "say b", lang="uk")
            await idle_with(c, "dA", 2)
        a, b = stdin_msgs(chat_env)
        assert not [x for x in _blocks(a) if "language" in x or "Мову" in x]
        assert any("українською" in x for x in _blocks(b))
    run(go())


def test_bad_lang_is_ignored(chat_env):
    async def go():
        async with bridge_client() as c:
            await send(c, "dA", "/help", lang="fr")
            h = await idle_with_system(c, "dA", 1)
            assert h["lang"] == "uk" and "лише в терміналі" in h["messages"][-1]["text"]
    run(go())


@pytest.mark.parametrize("cmd,words", [
    ("/help", "only works in the terminal"),
    ("/model sonnet", "settings"),
    ("/nope", "There is no /nope command"),
])
def test_system_notes_are_in_english_when_lang_is_en(chat_env, cmd, words):
    async def go():
        async with bridge_client() as c:
            await send(c, "dA", "say a", lang="en")
            await idle_with(c, "dA", 1)
            await send(c, "dA", cmd, lang="en")
            h = await idle_with_system(c, "dA", 1)
            note = h["messages"][-1]["text"]
            assert words in note, note
            assert not re.search("[а-яіїєґ]", note, re.I), note
    run(go())


def test_clear_note_follows_the_language(chat_env):
    async def go():
        async with bridge_client() as c:
            await send(c, "dA", "/clear", lang="en")
            h = await idle_with_system(c, "dA", 1)
            assert h["messages"][-1]["text"] == "Started a new conversation. Claude does not see the earlier messages."
            await send(c, "dA", "/clear", lang="uk")
            h = await idle_with_system(c, "dA", 2)
            assert h["messages"][-1]["text"] == "Почав нову розмову. Claude не бачить попередні повідомлення."
    run(go())


def test_chat_load_sets_the_language_and_it_survives_a_restart(chat_env):
    async def go():
        async with bridge_client() as c:
            async with Tab(c, "dA") as t:
                await t.ws.send_str(json.dumps({"type": "chat-load", "lang": "en"}))
                ev = await until(lambda: next((e for e in t.events if e["kind"] == "history"), None),
                                 what="history event")
                assert ev["lang"] == "en"
            await send(c, "dA", "/help")           # an HTTP send without lang
            h = await idle_with_system(c, "dA", 1)
            assert "only works in the terminal" in h["messages"][-1]["text"]
        chat.reset()
        async with bridge_client() as c:
            assert (await history(c, "dA"))["lang"] == "en"
    run(go())


def test_chat_send_over_the_socket_carries_the_language(chat_env):
    async def go():
        async with bridge_client() as c:
            async with Tab(c, "dA") as t:
                await t.ws.send_str(json.dumps({"type": "chat-send", "text": "/exit", "lang": "en"}))
                await idle_with_system(c, "dA", 1)
        assert starts(chat_env) == []          # no Claude for a terminal command
        assert cur("dA").lang == "en"
    run(go())


@pytest.mark.parametrize("kind,raw,word", [
    ("authentication_failed", "Not logged in", "/login"),
    ("rate_limit", "limit", "limit"),
    ("server_error", "API Error: 529 Overloaded", "server"),
    (None, "", "error"),
])
def test_error_text_in_english(kind, raw, word):
    text = chat.error_text(kind, raw, "en")
    assert word in text.lower() or word in text
    first = text.splitlines()[0]
    assert not re.search("[а-яіїєґ]", first, re.I) and not re.search("[—–\"«»“”„]", first), first


# ─── figmosha.py follows the session's file ───────────────────────────────

class _Recorder(BaseHTTPRequestHandler):
    bodies = []

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        _Recorder.bodies.append(json.loads(self.rfile.read(n)))
        b = json.dumps({"ok": True, "result": "x", "value": "x", "logs": [], "elapsed_ms": 1}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def log_message(self, *a):
        pass


@pytest.mark.parametrize("env_target,flag,expected", [
    ("dBanner", None, "dBanner"),        # inside a chat session: no -T needed
    ("dBanner", "Other", "Other"),       # an explicit -T still wins
    (None, None, None),                  # outside a session: unchanged
])
def test_figmosha_cli_targets_the_session_file(env_target, flag, expected):
    _Recorder.bodies = []
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Recorder)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        env = {k: v for k, v in os.environ.items() if k != "FIGMOSHA_TARGET"}
        env["FIGMOSHA_PORT"] = str(srv.server_address[1])
        if env_target:
            env["FIGMOSHA_TARGET"] = env_target
        cmd = [sys.executable, str(ROOT / "figmosha.py"), "exec"] + (["-T", flag] if flag else []) + ["return 1"]
        subprocess.run(cmd, env=env, capture_output=True, timeout=30)
    finally:
        srv.shutdown()
    assert _Recorder.bodies, "figmosha.py did not call the bridge"
    assert _Recorder.bodies[0].get("target") == expected

# ═══ edge branches: commands, errors, sessions, queue, quotes, photos ═══

def errors(h):
    return [m for m in h["messages"] if m["from"] == "system" and m.get("error")]


def system(h):
    return [m for m in h["messages"] if m["from"] == "system"]


def user_contents(tmp_path):
    return [m["message"]["content"] for m in stdin_msgs(tmp_path) if m["type"] == "user"]


async def errored(c, doc, n=1):
    """Wait until the chat is idle and shows at least n error lines."""
    async def ok():
        h = await history(c, doc)
        return h if not h["busy"] and len(errors(h)) >= n else None
    return await until(ok, timeout=12, what=f"{n} error line(s) and idle")


class Peer:
    """A plugin socket that records what the bridge pushes."""

    def __init__(self, fail=False):
        self.fail = fail
        self.got = []

    async def send_str(self, msg):
        if self.fail:
            raise ConnectionResetError("gone")
        self.got.append(json.loads(msg))

    def events(self):
        """The turn's events; the list and phase events have their own tests."""
        return [m["event"] for m in self.got if m["event"]["kind"] not in ("chats", "phase")]


def with_peers(monkeypatch, *pairs):
    monkeypatch.setattr(chat, "_peers", lambda doc: list(pairs))


class FakeProc:
    """Enough of an asyncio process for Session._read."""

    def __init__(self, out=b"", err=b"", code=0, limit=1000):
        self.stdout = asyncio.StreamReader(limit=limit)
        self.stderr = asyncio.StreamReader()
        self.stdout.feed_data(out)
        self.stdout.feed_eof()
        self.stderr.feed_data(err)
        self.stderr.feed_eof()
        self.returncode = code

    async def wait(self):
        return self.returncode


def line(obj):
    return (json.dumps(obj, ensure_ascii=False) + "\n").encode("utf-8")


# ─── pure helpers: slash_command, _is_known, _command ─────────────────────

@pytest.mark.parametrize("text,name", [
    ("/Clear", "clear"),
    ("/HELP me", "help"),
    ("/review-it src", "review-it"),
    ("/plugin:skill.x", "plugin:skill.x"),
    ("/compact\nkeep the colors", "compact"),
    ("/", None),
    ("/ x", None),
    ("//x", None),
    ("hi /clear", None),
    ("", None),
    (None, None),
])
def test_slash_command_parses_the_name(text, name):
    assert chat.slash_command(text) == name


def test_is_known_matches_names_and_aliases_in_any_case():
    cmds = [{"name": "Usage", "aliases": ["Cost", "stats"]}, {"name": "init"}]
    assert chat._is_known("usage", cmds)
    assert chat._is_known("cost", cmds)
    assert chat._is_known("stats", cmds)
    assert chat._is_known("init", cmds)
    assert not chat._is_known("cos", cmds)
    assert not chat._is_known("nope", cmds)
    assert not chat._is_known("init", [])


def test_command_normalizes_one_entry():
    c = chat._command({"name": "x", "argumentHint": "<a>", "description": None,
                       "aliases": ["ok", "with space", 5, "", "-bad", "y.z"]})
    assert c == {"name": "x", "description": "", "hint": "<a>", "aliases": ["ok", "y.z"]}
    assert chat._command({"name": "y", "hint": "h", "argumentHint": "other"})["hint"] == "h"
    assert chat._command({"name": "z", "aliases": None})["aliases"] == []


# ─── stored list of commands ──────────────────────────────────────────────

def _write_commands(raw):
    chat.DATA_DIR.mkdir(parents=True, exist_ok=True)
    (chat.DATA_DIR / "commands.json").write_text(raw, encoding="utf-8")


@pytest.mark.parametrize("raw", ["{oops", "[1, 2]", '{"commands": "x"}', '{"other": []}', "null"])
def test_known_commands_is_none_for_a_bad_file(raw):
    _write_commands(raw)
    assert chat.known_commands() is None
    assert [c["name"] for c in chat.commands()] == [c["name"] for c in chat.FALLBACK_COMMANDS]


def test_known_commands_is_none_without_a_file():
    assert chat.known_commands() is None


def test_known_commands_drops_entries_without_a_name():
    _write_commands(json.dumps({"commands": [{"name": "ok"}, {"name": 5}, "x", None, {}]}))
    assert chat.known_commands() == [{"name": "ok"}]


def test_fallback_commands_offer_clear_with_aliases_and_no_locked_ones():
    got = {c["name"]: c for c in chat.commands()}
    assert got["clear"]["aliases"] == ["reset", "new"]
    assert got["compact"]["hint"]
    assert not set(got) & chat.LOCKED_COMMANDS
    assert all(set(c) == {"name", "description", "hint", "aliases"} for c in got.values())


def test_stored_list_hides_locked_commands():
    _write_commands(json.dumps({"commands": [{"name": "model"}, {"name": "init"}, {"name": "fast"}]}))
    assert [c["name"] for c in chat.commands()] == ["init"]


def test_merge_commands_reports_changes_only():
    assert chat._merge_commands([]) is False
    assert chat._merge_commands(None) is False
    assert chat._merge_commands(["bad name", 5, None, {"name": 3}]) is False   # nothing valid
    assert not (chat.DATA_DIR / "commands.json").exists()
    assert chat._merge_commands(["init", "compact"]) is True
    assert chat._merge_commands(["init", "compact"]) is False                  # same list again
    assert [c["name"] for c in chat.known_commands()] == ["init", "compact"]


def test_merge_commands_by_name_keeps_descriptions_from_the_last_full_list():
    chat._merge_commands([{"name": "review-it", "description": "A skill", "argumentHint": "[t]"},
                          {"name": "init", "description": "Init"}])
    assert chat._merge_commands(["review-it", "context"]) is True     # init dropped, context new
    got = {c["name"]: c for c in chat.known_commands()}
    assert set(got) == {"review-it", "context"}
    assert got["review-it"]["description"] == "A skill" and got["review-it"]["hint"] == "[t]"
    assert got["context"] == {"name": "context", "description": "", "hint": "", "aliases": []}


# ─── slash commands end to end ────────────────────────────────────────────

def test_any_command_goes_to_claude_before_it_ever_ran(chat_env):
    """With no stored list the bridge cannot tell an unknown command; Claude decides."""
    async def go():
        async with bridge_client() as c:
            await send(c, "dA", "/nope here")
            h = await idle_with(c, "dA", 1)
            assert system(h) == []
        assert user_texts(chat_env) == ["/nope here"]
    run(go())


def test_command_alias_from_claudes_list_goes_to_claude(chat_env):
    async def go():
        async with bridge_client() as c:
            chat._merge_commands([{"name": "usage", "aliases": ["cost"]}])
            await send(c, "dA", "/COST")
            h = await idle_with(c, "dA", 1)
            assert system(h) == []
        assert user_texts(chat_env) == ["/COST"]
    run(go())


@pytest.mark.parametrize("text", ["/RESET", "/Clear now please"])
def test_clear_is_case_insensitive_and_ignores_args(chat_env, text):
    async def go():
        async with bridge_client() as c:
            await send(c, "dA", "say a")
            await idle_with(c, "dA", 1)
            await send(c, "dA", text)
            async def done():
                h = await history(c, "dA")
                return h if not h["busy"] and system(h) else None
            h = await until(done, what="clear note")
            assert h["session"] is None and system(h)[-1]["text"] == chat.tr("uk", "cleared", agent="Claude")
        assert text not in user_texts(chat_env)
    run(go())


@pytest.mark.parametrize("text,cmd", [
    ("/HELP", "help"), ("/status now", "status"), ("/memory", "memory"),
])
def test_terminal_commands_with_case_or_args_are_not_sent(chat_env, text, cmd):
    async def go():
        async with bridge_client() as c:
            status, body = await send(c, "dA", text)
            assert status == 200 and body["ok"]
            h = await history(c, "dA")
            note = system(h)[-1]
            assert note["text"] == chat.tr("uk", "terminal", cmd=cmd) and not note.get("error")
            assert h["busy"] is False
        assert starts(chat_env) == []
    run(go())


def test_terminal_command_wins_over_claudes_list(chat_env):
    """/status is not in Claude's list; it is still a terminal one, not an unknown one."""
    async def go():
        async with bridge_client() as c:
            chat._merge_commands(["init"])
            await send(c, "dA", "/status")
            h = await history(c, "dA")
            assert [m["text"] for m in system(h)] == [chat.tr("uk", "terminal", cmd="status")]
        assert starts(chat_env) == []
    run(go())


def test_slash_text_with_a_photo_is_a_normal_message(chat_env):
    """A photo turns /clear into plain text for Claude, not a new session."""
    async def go():
        async with bridge_client() as c:
            await send(c, "dA", "say a")
            await idle_with(c, "dA", 1)
            sid = cur("dA").session_id
            await send(c, "dA", "/clear", images=[f"data:image/png;base64,{PNG}"])
            h = await idle_with(c, "dA", 2)
            assert h["session"] == sid and system(h) == []
        assert user_texts(chat_env)[-1] == "/clear"
        assert len(starts(chat_env)) == 1
    run(go())


def test_slash_text_as_an_answer_is_sent_with_its_question(chat_env):
    async def go():
        async with bridge_client() as c:
            await send(c, "dA", "say Ок\n```questions\nЯка команда?\n```")
            h = await idle_with(c, "dA", 1)
            q = next(m for m in h["messages"] if m.get("questions"))
            await send(c, "dA", "/help", answer={"msg": q["id"], "i": 0})
            h = await idle_with(c, "dA", 2)
            assert system(h) == []
        sent = user_texts(chat_env)[-1]
        assert sent.endswith("/help") and "Яка команда?" in sent
    run(go())


# ─── error_text variants ──────────────────────────────────────────────────

def _line(kind):
    return next(e[2] for e in chat.ERRORS if e[0] == kind)


def test_error_text_kind_wins_over_the_text():
    assert chat.error_text("rate_limit", "Not logged in").splitlines()[0] == _line("rate_limit")


def test_error_text_unknown_kind_falls_back_to_the_text():
    assert chat.error_text("weird_kind", "Credit balance is too low").splitlines()[0] == _line("billing_error")
    assert chat.error_text("weird_kind", "nothing known").startswith(chat.GENERIC_ERROR)


def test_error_text_trims_and_drops_an_empty_detail():
    assert chat.error_text(None, "  \n ") == chat.GENERIC_ERROR
    assert chat.error_text(None, None) == chat.GENERIC_ERROR
    assert chat.error_text("rate_limit", "") == chat.ERRORS[1][2]
    assert chat.error_text(None, "  Prompt is too long \n") == _line("invalid_request") + "\nPrompt is too long"


def test_every_language_has_every_text_and_error_line():
    assert set(chat.TEXTS["vi"]) == set(chat.TEXTS["en"]) == set(chat.TEXTS["uk"])
    assert all(len(e) == 5 for e in chat.ERRORS)
    assert chat.error_text("rate_limit", "", "vi") == chat.ERRORS[1][4]
    assert chat.error_text(None, "", "vi") == chat.GENERIC_ERROR_VI


# ─── a lost session (--resume finds nothing) ──────────────────────────────

def _wrapper(tmp_path, on_resume):
    """A claude that fails on --resume as on_resume says, and is the fake one otherwise."""
    p = tmp_path / "wrap_claude.py"
    p.write_text(
        "import json, os, sys, time\n"
        "args = sys.argv[1:]\n"
        "if '--resume' in args:\n"
        f"{on_resume}"
        f"os.execv(sys.executable, [sys.executable, {str(FAKE)!r}] + args)\n",
        encoding="utf-8")
    return [sys.executable, str(p)]


def _saved(doc, sid):
    chat.DATA_DIR.mkdir(parents=True, exist_ok=True)
    (chat.DATA_DIR / "sessions.json").write_text(json.dumps({skey(doc): sid}))


def test_lost_session_seen_only_in_stderr_starts_a_new_one(chat_env):
    """No result line: the reader finds No conversation found in stderr."""
    async def go():
        _saved("dA", "old-1")
        chat.CLAUDE_CMD = _wrapper(chat_env, (
            "    sys.stderr.write('No conversation found with session ID: old-1\\n')\n"
            "    sys.stderr.flush()\n"
            "    sys.exit(1)\n"))
        async with bridge_client() as c:
            await send(c, "dA", "say привіт")
            h = await idle_with(c, "dA", 1)
            assert h["messages"][-1]["text"] == "привіт"
            assert errors(h) == []
            assert [m["text"] for m in system(h)] == [chat.tr("uk", "lost")]
            assert h["session"] and h["session"] != "old-1"
        s = starts(chat_env)
        assert len(s) == 1 and "--resume" not in s[0]["argv"]
    run(go())


def test_lost_session_process_that_stays_alive_is_killed(chat_env):
    """The lost result came, but the process does not exit: it is killed, not waited for."""
    async def go():
        _saved("dA", "old-2")
        chat.CLAUDE_CMD = _wrapper(chat_env, (
            "    print(json.dumps({'type': 'result', 'subtype': 'error_during_execution',"
            " 'is_error': True, 'errors': ['No conversation found with session ID: old-2']}),"
            " flush=True)\n"
            "    time.sleep(15)\n"
            "    sys.exit(0)\n"))           # never falls through to the fake claude
        async with bridge_client() as c:
            t0 = time.monotonic()
            await send(c, "dA", "say швидко")
            h = await idle_with(c, "dA", 1)
            assert time.monotonic() - t0 < 4          # no 5 s wait for the old reader
            assert h["messages"][-1]["text"] == "швидко" and errors(h) == []
            assert system(h)[0]["text"] == chat.tr("uk", "lost")
        saved = json.loads((chat.DATA_DIR / "sessions.json").read_text())
        assert saved[skey("dA")] == starts(chat_env)[0]["session"]
    run(go())


# ─── OSError and other failures around a turn ─────────────────────────────

def test_sessions_file_that_cannot_be_written_does_not_stop_the_chat(chat_env, capsys):
    async def go():
        (chat.DATA_DIR / "sessions.json").mkdir(parents=True)   # a folder where the file should be
        async with bridge_client() as c:
            await send(c, "dA", "say працює")
            h = await idle_with(c, "dA", 1)
            assert h["messages"][-1]["text"] == "працює" and errors(h) == []
            assert h["session"]                        # kept in memory
            await send(c, "dA", "say ще")
            await idle_with(c, "dA", 2)
        assert len(starts(chat_env)) == 1              # the same process answers both
    run(go())
    assert "cannot save sessions.json" in capsys.readouterr().err


def test_save_session_id_none_for_an_unknown_doc_writes_nothing():
    chat._save_session_id("dA", None)
    assert not (chat.DATA_DIR / "sessions.json").exists()
    chat._save_session_id("dA", "s1")
    chat._save_session_id("dB", "s2")
    chat._save_session_id("dA", None)
    assert json.loads((chat.DATA_DIR / "sessions.json").read_text()) == {"dB": "s2"}


def test_claude_dying_under_the_write_reports_its_own_stderr(monkeypatch):
    async def go():
        chat.CLAUDE_CMD = [sys.executable, "-c",
                           "import sys; sys.stderr.write('bad flag\\n'); sys.exit(2)"]

        async def write(self, obj):
            await asyncio.wait_for(self.proc.wait(), 5)     # the process is gone by now
            raise BrokenPipeError("pipe")
        monkeypatch.setattr(chat.Session, "_write", write)
        async with bridge_client() as c:
            await send(c, "dA", "hi")
            h = await errored(c, "dA")
            e = errors(h)[0]["text"]
            assert "код 2" in e and "bad flag" in e
            assert "Не вдалося запустити" not in e
    run(go())


# ─── /clear when the old process will not exit ────────────────────────────


# ─── process argv and environment ─────────────────────────────────────────

def test_argv_carries_the_file_name_and_cleans_the_environment(monkeypatch):
    async def go():
        monkeypatch.setenv("CLAUDECODE", "1")
        with_peers(monkeypatch, (Peer(), ""), (Peer(), "Banner"))
        argv, env = fresh("dA")._argv()
        assert "CLAUDECODE" not in env                  # the bridge may run inside Claude Code
        assert env["PYTHONIOENCODING"] == "utf-8"
        assert env["FIGMOSHA_FILE"] == "Banner"          # the first tab with a name
        prompt = argv[argv.index("--append-system-prompt") + 1]
        assert '"Banner"' in prompt
        assert "--resume" not in argv
    run(go())


def test_argv_without_a_file_name_uses_the_doc_id(monkeypatch):
    async def go():
        with_peers(monkeypatch)
        argv, env = fresh("dA")._argv()
        assert env["FIGMOSHA_FILE"] == "" and env["FIGMOSHA_TARGET"] == "dA"
        assert '"dA"' in argv[argv.index("--append-system-prompt") + 1]
    run(go())


def test_argv_resumes_the_saved_session_id():
    async def go():
        chat._write_json(chat.DATA_DIR / "sessions.json", {skey("dA"): "sess-saved", "dB": "other"})
        s = fresh("dA")
        assert s.session_id == "sess-saved"
        argv, _ = s._argv()
        assert argv[-2:] == ["--resume", "sess-saved"]
    run(go())


def test_claude_from_the_native_installer_is_found_off_the_path(tmp_path, monkeypatch):
    home = tmp_path / "home"
    (home / ".local" / "bin").mkdir(parents=True)
    exe = home / ".local" / "bin" / "claude"
    exe.write_text("")
    monkeypatch.setattr(chat.Path, "home", classmethod(lambda cls: home))
    monkeypatch.setattr(chat.shutil, "which", lambda name: None)
    monkeypatch.setattr(chat, "CLAUDE_CMD", ["claude", "--x"])
    assert chat._home_claude("claude") == str(exe)
    assert chat._home_claude("other-cli") is None        # only the plain claude command
    argv, _ = fresh("dA")._argv()
    assert argv[0] == str(exe) and argv[1] == "--x"
    (home / ".local" / "bin" / "claude.exe").write_text("")
    assert chat._home_claude("claude") == str(home / ".local" / "bin" / "claude.exe")  # Windows first
    exe.unlink()
    (home / ".local" / "bin" / "claude.exe").unlink()
    assert chat._home_claude("claude") is None


# ─── session id save and load ─────────────────────────────────────────────

def test_a_new_session_id_mid_stream_is_saved_next_to_the_others(monkeypatch):
    async def go():
        with_peers(monkeypatch)
        chat._write_json(chat.DATA_DIR / "sessions.json", {"dB": "b-1"})
        s = fresh("dA")
        await s._on_event({"type": "system", "subtype": "other", "session_id": "a-1"})
        await s._on_event({"type": "system", "subtype": "other", "session_id": "a-2"})
        assert s.session_id == "a-2"
        assert json.loads((chat.DATA_DIR / "sessions.json").read_text()) == {"dB": "b-1", skey("dA"): "a-2"}
        chat._save_session_id("dA", None, chat=s.chat)
        assert json.loads((chat.DATA_DIR / "sessions.json").read_text()) == {"dB": "b-1"}
    run(go())


# ─── history persistence ──────────────────────────────────────────────────

def test_next_id_from_the_file_is_kept_when_it_is_ahead(monkeypatch):
    async def go():
        with_peers(monkeypatch)
        f = hfile("dA")
        chat._write_json(f, {"next_id": 50, "messages": [{"id": 2, "from": "me", "text": "a", "t": 1}]})
        s = fresh("dA")
        m = await s.add("me", "b", images=[], quote=None, answer="")
        assert m["id"] == 50
        assert set(m) == {"id", "from", "text", "t"}       # empty extras are not stored
        saved = json.loads(f.read_text(encoding="utf-8"))
        assert saved["next_id"] == 51 and [x["id"] for x in saved["messages"]] == [2, 50]
        chat._write_json(f, {"next_id": 1, "messages": [{"id": 7, "from": "me", "text": "a", "t": 1}]})
        s = fresh("dA")
        assert (await s.add("me", "c"))["id"] == 8           # never reuses an id from the file
    run(go())


# ─── push and streaming events ────────────────────────────────────────────

def test_a_broken_socket_does_not_stop_events_to_the_others(monkeypatch):
    async def go():
        bad, good = Peer(fail=True), Peer()
        with_peers(monkeypatch, (bad, "x"), (good, "x"))
        s = fresh("dA")
        await s.push({"kind": "busy", "busy": True})
        assert good.got == [{"type": "chat", "doc": "dA", "chat": chat.current_id("dA"), "event": {"kind": "busy", "busy": True}}]
    run(go())


def test_only_text_deltas_are_streamed(monkeypatch):
    async def go():
        p = Peer()
        with_peers(monkeypatch, (p, "x"))
        s = fresh("dA")
        for e in ({"type": "content_block_start", "content_block": {"type": "text"}},
                  {"type": "content_block_delta", "delta": {"type": "input_json_delta", "partial_json": "{"}},
                  {"type": "content_block_delta", "delta": {"type": "thinking_delta", "thinking": "hm"}},
                  {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "Привіт"}}):
            await s._on_event({"type": "stream_event", "event": e})
        assert p.events() == [{"kind": "delta", "text": "Привіт"}]
    run(go())


def test_activity_is_capped_and_cleared_when_idle(monkeypatch):
    async def go():
        p = Peer()
        with_peers(monkeypatch, (p, "x"))
        s = fresh("dA")
        await s.set_busy(True)
        for i in range(chat.ACTIVITY_LIMIT + 5):
            await s._on_event({"type": "assistant", "message": {"content": [
                {"type": "tool_use", "name": "Bash", "input": {"command": f"c{i}"}}]}})
        assert len(s.activity) == chat.ACTIVITY_LIMIT
        assert s.activity[0]["text"] == "Bash: c5" and s.activity[-1]["text"] == f"Bash: c{chat.ACTIVITY_LIMIT + 4}"
        assert s.state()["activity"] == s.activity
        await s.set_busy(False)
        await s.set_busy(False)                            # same state: no second event
        assert s.activity == []
        busy = [e for e in p.events() if e["kind"] == "busy"]
        assert busy == [{"kind": "busy", "busy": True}, {"kind": "busy", "busy": False}]
    run(go())


def test_commands_event_only_when_the_list_changes(monkeypatch):
    async def go():
        p = Peer()
        with_peers(monkeypatch, (p, "x"))
        s = fresh("dA")
        init = {"type": "system", "subtype": "init", "slash_commands": ["clear", "compact"]}
        await s._on_event(init)
        await s._on_event(init)
        cmds = [e for e in p.events() if e["kind"] == "commands"]
        assert len(cmds) == 1
        assert [c["name"] for c in cmds[0]["commands"]] == ["clear", "compact"]
    run(go())


def test_api_error_kind_lasts_one_turn_only(monkeypatch):
    async def go():
        with_peers(monkeypatch)
        s = fresh("dA")
        loop = asyncio.get_running_loop()
        s.turn = loop.create_future()
        await s._on_event({"type": "assistant", "error": "rate_limit", "is_api_error_message": True,
                           "message": {"content": [{"type": "text", "text": "x"}]}})
        assert s.messages == []                            # the CLI's English line is not shown
        await s._on_event({"type": "result", "subtype": "success", "is_error": True, "result": "boom"})
        assert s.turn.result() == _line("rate_limit") + "\nboom"
        s.turn = loop.create_future()
        await s._on_event({"type": "result", "subtype": "success", "is_error": True, "result": "boom"})
        assert s.turn.result() == chat.GENERIC_ERROR + "\nboom"
    run(go())


def test_error_result_while_stopping_is_silent(monkeypatch):
    async def go():
        with_peers(monkeypatch)
        s = fresh("dA")
        s.turn = asyncio.get_running_loop().create_future()
        s.stopping = True
        await s._on_event({"type": "result", "subtype": "error_during_execution", "is_error": True})
        assert s.turn.result() is None
    run(go())


# ─── the reader ───────────────────────────────────────────────────────────

def test_an_output_line_over_the_limit_is_skipped(monkeypatch):
    async def go():
        with_peers(monkeypatch)
        s = fresh("dA")
        s.turn = asyncio.get_running_loop().create_future()
        proc = FakeProc(out=b'{"type": "assistant", "x": "' + b"y" * 5000 + b'"}\n'
                        + line({"type": "assistant", "message": {"content": [{"type": "text", "text": "після"}]}})
                        + line({"type": "result", "subtype": "success", "is_error": False}))
        s.proc = proc
        await s._read(proc)
        assert [m["text"] for m in s.messages] == ["після"]
        assert s.turn.result() is None and s.proc is None
    run(go())


def test_exit_with_a_lost_session_on_stderr_marks_it_lost(monkeypatch):
    async def go():
        with_peers(monkeypatch)
        s = fresh("dA")
        s.turn = asyncio.get_running_loop().create_future()
        proc = FakeProc(err=b"No conversation found with session ID: x\n", code=1)
        await s._read(proc)
        assert s.lost is True
        assert "(код 1)" in s.turn.result() and "No conversation found" in s.turn.result()
    run(go())


def test_exit_while_stopping_ends_the_turn_without_an_error(monkeypatch):
    async def go():
        with_peers(monkeypatch)
        s = fresh("dA")
        s.turn = asyncio.get_running_loop().create_future()
        s.stopping = True
        await s._read(FakeProc(err=b"killed\n", code=-9))
        assert s.turn.result() is None and s.lost is False
    run(go())


# ─── a turn that fails under the write ────────────────────────────────────


def test_write_error_with_a_live_process_says_it_could_not_start(chat_env, monkeypatch):
    async def bad_write(self, obj):
        raise ConnectionResetError("reset")

    async def go():
        monkeypatch.setattr(chat.Session, "_write", bad_write)
        async with bridge_client() as c:
            await send(c, "dA", "say x")
            h = await errored(c, "dA")
            assert errors(h)[-1]["text"] == chat.tr("uk", "no_start", e="reset")
            assert h["busy"] is False
    run(go())


def test_an_unexpected_error_in_a_turn_never_leaves_the_chat_busy(chat_env, monkeypatch):
    real = chat.Session._write
    calls = []

    async def flaky(self, obj):
        calls.append(obj)
        if len(calls) == 1:
            raise RuntimeError("oops")
        await real(self, obj)

    async def go():
        monkeypatch.setattr(chat.Session, "_write", flaky)
        async with bridge_client() as c:
            await send(c, "dA", "say перша")
            h = await errored(c, "dA")
            assert errors(h)[-1]["text"] == chat.tr("uk", "broken", e="oops")
            await send(c, "dA", "say друга")
            h = await idle_with(c, "dA", 1)
            assert h["messages"][-1]["text"] == "друга"
        assert len(starts(chat_env)) == 1                  # the same process took the next turn
    run(go())


# ─── queue and stop ───────────────────────────────────────────────────────

def test_queued_turns_keep_the_chat_busy_until_the_last(chat_env):
    async def go():
        async with bridge_client() as c:
            async with Tab(c, "dA") as t:
                await send(c, "dA", "hold a")
                await send(c, "dA", "say b")
                await send(c, "dA", "say c")
                release(chat_env)
                await idle_with(c, "dA", 3)
                await until(lambda: {"kind": "busy", "busy": False} in t.events)
                busy = [e for e in t.events if e["kind"] == "busy"]
                assert busy == [{"kind": "busy", "busy": True}, {"kind": "busy", "busy": False}]
        assert user_contents(chat_env) == ["hold a", "say b", "say c"]
    run(go())


def test_stop_drops_the_queued_messages_too(chat_env):
    async def go():
        async with bridge_client() as c:
            await send(c, "dA", "slow")
            await until(lambda: cur("dA").sent, what="slow reached claude")
            await send(c, "dA", "say в черзі")
            assert cur("dA").inbox.qsize() == 1
            await c.post("/chat/stop", json={"doc": "dA"}, headers=PLUGIN)
            await until(lambda: not cur("dA").busy, what="idle after stop")
            await send(c, "dA", "say далі")                    # the queue is in order: a dropped
            h = await idle_with(c, "dA", 2)                    # message would go before this one
            assert h["messages"][-1]["text"] == "далі"
            assert "say в черзі" in [m["text"] for m in h["messages"]]   # still in the chat
            assert errors(h) == []
        assert "say в черзі" not in user_contents(chat_env)              # never sent to Claude
    run(go())


def test_stop_before_the_worker_takes_the_message_just_goes_idle(monkeypatch):
    async def go():
        p = Peer()
        with_peers(monkeypatch, (p, "x"))
        s = chat.session("dA")
        await s.set_busy(True)
        s.inbox.put_nowait("say x")
        await chat.stop("dA")
        assert s.busy is False and s.stopping is False and s.inbox.empty()
        assert p.events()[-1] == {"kind": "busy", "busy": False}
    run(go())


def test_stop_on_an_idle_session_pushes_nothing(monkeypatch):
    async def go():
        p = Peer()
        with_peers(monkeypatch, (p, "x"))
        s = chat.session("dA")
        await chat.stop("dA")
        await chat.stop("dNobody")                         # no session at all
        assert p.got == [] and s.stopping is False
        assert chat.status_of("dA") == {"busy": False} and chat.status_of("dNobody") is None
    run(go())


# ─── closing and /clear with a process that will not exit ─────────────────


def test_new_session_kills_a_process_that_will_not_exit(monkeypatch):
    async def go():
        with_peers(monkeypatch)
        s = fresh("dA")
        s.session_id = "old"
        chat._save_session_id("dA", "old", chat=s.chat)
        s.proc = await asyncio.create_subprocess_exec(
            sys.executable, "-c", "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(30)",
            stdin=asyncio.subprocess.PIPE)
        proc = s.proc
        t0 = time.monotonic()
        await s._new_session()
        assert time.monotonic() - t0 < 10                  # killed, not waited out (sleep 30)
        assert proc.returncode is not None
        assert s.proc is None and s.session_id is None
        assert skey("dA") not in chat._sessions()
        assert s.messages[-1]["from"] == "system" and not s.messages[-1].get("error")
    run(go())


# ─── quotes and answers in the content ────────────────────────────────────

def seed_history(messages):
    chat._write_json(hfile("dA"),
                     {"next_id": max(m["id"] for m in messages) + 1, "messages": messages})


def test_multi_line_quote_is_sent_as_a_block_quote(chat_env):
    async def go():
        seed_history([{"id": 1, "from": "claude", "text": "рядок 1\nрядок 2", "t": 1}])
        async with bridge_client() as c:
            await send(c, "dA", "say ок", quote=1)
            await idle_with(c, "dA", 2)
        assert user_contents(chat_env)[-1] == "[Цитата з чату]\n> рядок 1\n> рядок 2\n\nsay ок"
    run(go())


@pytest.mark.parametrize("quote", [True, 99, "1", 1.0])
def test_a_quote_that_is_not_a_known_message_id_is_ignored(chat_env, quote):
    async def go():
        seed_history([{"id": 1, "from": "claude", "text": "ціль", "t": 1}])
        async with bridge_client() as c:
            await send(c, "dA", "say ок", quote=quote)
            h = await idle_with(c, "dA", 2)
            assert "quote" not in [m for m in h["messages"] if m["from"] == "me"][-1]
        assert user_contents(chat_env)[-1] == "say ок"
    run(go())


def test_answer_wins_over_a_quote_and_has_a_fixed_prefix(chat_env):
    async def go():
        seed_history([{"id": 1, "from": "claude", "text": "інше", "t": 1},
                      {"id": 2, "from": "claude", "text": "Питаю.", "t": 1,
                       "questions": ["Який шрифт?", "Який колір?"]}])
        async with bridge_client() as c:
            await send(c, "dA", "Синій", answer={"msg": 2, "i": 1}, quote=1)
            h = await idle_with(c, "dA", 3)
            mine = [m for m in h["messages"] if m["from"] == "me"][-1]
            assert mine["answer"] == {"msg": 2, "i": 1}
            assert mine["quote"] == {"id": 2, "from": "claude", "text": "Питання 2. Який колір?"}
        assert user_contents(chat_env)[-1] == "[Відповідь на твоє питання: Питання 2. Який колір?]\nСиній"
    run(go())


@pytest.mark.parametrize("answer", [{"msg": 2, "i": -1}, {"msg": 2, "i": 2}, {"msg": 9, "i": 0},
                                    {"msg": 2}, {"msg": "2", "i": 0}, [2, 0]])
def test_an_answer_to_no_real_question_falls_back_to_plain_text(chat_env, answer):
    async def go():
        seed_history([{"id": 2, "from": "claude", "text": "Питаю.", "t": 1, "questions": ["А?", "Б?"]}])
        async with bridge_client() as c:
            await send(c, "dA", "say ок", answer=answer)
            h = await idle_with(c, "dA", 2)
            mine = [m for m in h["messages"] if m["from"] == "me"][-1]
            assert "answer" not in mine and "quote" not in mine
        assert user_contents(chat_env)[-1] == "say ок"
    run(go())


def test_a_bool_answer_index_is_refused_like_a_bool_quote(chat_env):
    async def go():
        seed_history([{"id": 2, "from": "claude", "text": "Питаю.", "t": 1, "questions": ["А?", "Б?"]}])
        async with bridge_client() as c:
            await send(c, "dA", "say ок", answer={"msg": 2, "i": True})
            h = await idle_with(c, "dA", 2)
            assert "answer" not in [m for m in h["messages"] if m["from"] == "me"][-1]
    run(go())


def test_a_bool_answer_msg_id_is_refused_like_a_bool_quote(chat_env):
    async def go():
        # True == 1: a bool msg id would find message 1 and take its question 0.
        seed_history([{"id": 1, "from": "claude", "text": "Питаю.", "t": 1, "questions": ["А?", "Б?"]}])
        async with bridge_client() as c:
            await send(c, "dA", "say ок", answer={"msg": True, "i": 0})
            h = await idle_with(c, "dA", 2)
            assert "answer" not in [m for m in h["messages"] if m["from"] == "me"][-1]
    run(go())


# ─── photos in the content ────────────────────────────────────────────────

def test_photo_with_a_quote_sends_image_then_quote_then_text(chat_env):
    async def go():
        seed_history([{"id": 1, "from": "claude", "text": "ціль", "t": 1}])
        async with bridge_client() as c:
            await send(c, "dA", "say ок", images=[f"data:image/png;base64,{PNG}"], quote=1)
            await idle_with(c, "dA", 2)
        blocks = user_contents(chat_env)[-1]
        assert [b["type"] for b in blocks] == ["image", "text", "text"]
        assert blocks[1]["text"] == "[Цитата з чату]\n> ціль"
        assert blocks[2]["text"] == "say ок"
    run(go())


def test_photo_only_message_sends_only_image_blocks(chat_env):
    async def go():
        async with bridge_client() as c:
            await send(c, "dA", "", images=[f"data:image/png;base64,{PNG}"] * 2)
            await idle_with(c, "dA", 1)
        blocks = user_contents(chat_env)[-1]
        assert [b["type"] for b in blocks] == ["image", "image"]
    run(go())


def test_jpeg_with_line_breaks_is_saved_as_jpg(chat_env):
    async def go():
        wrapped = "\n".join(PNG[i:i + 20] for i in range(0, len(PNG), 20))
        async with bridge_client() as c:
            await send(c, "dA", "say ок", images=[f"data:image/jpeg;base64,{wrapped}"])
            h = await idle_with(c, "dA", 1)
            url = h["messages"][0]["images"][0]
            assert url.endswith(".jpg")
            r = await c.get(url, headers=PLUGIN)
            assert r.status == 200 and await r.read() == base64.b64decode(PNG)
        img = [b for b in user_contents(chat_env)[-1] if b["type"] == "image"][0]
        assert img["source"] == {"type": "base64", "media_type": "image/jpeg", "data": PNG}
    run(go())


def test_photos_over_the_limit_and_bad_padding_are_dropped_with_a_count(chat_env):
    async def go():
        good = f"data:image/png;base64,{PNG}"
        imgs = [good] * (chat.MAX_IMAGES - 1) + ["data:image/png;base64,abc"] + [good] * 2
        async with bridge_client() as c:
            await send(c, "dA", "say ок", images=imgs)
            h = await idle_with(c, "dA", 1)
            assert len(h["messages"][0]["images"]) == chat.MAX_IMAGES - 1
            note = errors(h)
            assert [m["text"] for m in note] == [chat.tr("uk", "photos_dropped", n=3)]
        assert len([b for b in user_contents(chat_env)[-1] if b["type"] == "image"]) == chat.MAX_IMAGES - 1
        assert len(list((chat.DATA_DIR / "uploads").iterdir())) == chat.MAX_IMAGES - 1
    run(go())


# ─── HTTP edges of the core routes ────────────────────────────────────────

def test_http_edges_of_send_stop_and_uploads():
    async def go():
        async with bridge_client() as c:
            r = await c.post("/chat/send", data=b"not json", headers={**PLUGIN, "Content-Type": "application/json"})
            assert r.status == 400 and (await r.json())["ok"] is False
            r = await c.post("/chat/stop", json={"doc": "../x"}, headers=PLUGIN)
            assert r.status == 400
            r = await c.get("/chat/uploads/" + "a" * 32 + ".png", headers=PLUGIN)
            assert r.status == 404 and (await r.json())["error"] == "not found"
            r = await c.get("/chat/uploads/x.png", headers=PLUGIN)
            assert r.status == 404 and (await r.json())["error"] == "bad file name"
    run(go())


# ─── selection context (docs/CHAT.md, Selection context) ──────────────────

CTX = {"page": {"id": "1:1", "name": "Logbook"},
       "sel": [{"id": "4:1", "name": "Header", "type": "FRAME"}], "more": 0,
       "in": [{"id": "2:1", "name": "Home", "type": "SECTION"}]}


def test_the_selection_goes_before_the_text_and_is_stored(chat_env):
    async def go():
        async with bridge_client() as c:
            await send(c, "dA", "say ок", context=CTX)
            h = await idle_with(c, "dA", 1)
            mine = [m for m in h["messages"] if m["from"] == "me"][-1]
            assert mine["context"] == CTX
            assert mine["text"] == "say ок"
        sent = user_contents(chat_env)[-1]
        assert sent == chat.context_line(CTX) + "\n\nsay ок"
        assert '"Header" FRAME 4:1' in sent and '"Home" SECTION 2:1' in sent and '"Logbook"' in sent
    run(go())


def test_the_context_line_for_nothing_and_for_many():
    page = {"page": {"id": "1:1", "name": "Logbook"}, "sel": [], "more": 0, "in": []}
    assert "Nothing selected" in chat.context_line(page)
    many = dict(CTX, sel=CTX["sel"] * 2, more=7)
    assert "+7 more" in chat.context_line(many)


@pytest.mark.parametrize("raw", ["x", 5, [], {"sel": "x"}, {"page": "p", "sel": []}, {"page": {"id": 1}, "sel": [1, 2]}])
def test_a_broken_context_is_dropped(raw):
    assert chat.clean_context(raw) is None


def test_a_context_is_capped():
    raw = {"page": {"id": "1:1", "name": "P" * 500, "extra": 1},
           "sel": [{"id": str(i), "name": "n", "type": "RECTANGLE", "x": 1} for i in range(1000)] + ["junk"],
           "more": "lots", "in": [{"id": str(i), "name": "s", "type": "SECTION"} for i in range(50)]}
    c = chat.clean_context(raw)
    assert len(c["sel"]) == 20 and c["more"] == 980 and len(c["in"]) == 5
    assert len(c["page"]["name"]) == 80 and "extra" not in c["page"] and "x" not in c["sel"][0]


def test_a_broken_context_still_sends_the_text(chat_env):
    async def go():
        async with bridge_client() as c:
            status, _ = await send(c, "dA", "say ок", context={"sel": "x"})
            assert status == 200
            h = await idle_with(c, "dA", 1)
            assert "context" not in [m for m in h["messages"] if m["from"] == "me"][-1]
        assert user_contents(chat_env)[-1] == "say ок"
    run(go())


def test_a_command_with_a_context_goes_as_is(chat_env):
    async def go():
        async with bridge_client() as c:
            await send(c, "dA", "say a")
            await idle_with(c, "dA", 1)
            await send(c, "dA", "/review-it src", context=CTX)
            await idle_with(c, "dA", 2)
        assert user_texts(chat_env)[-1] == "/review-it src"
    run(go())


def test_the_prompt_says_the_selection_is_not_a_limit():
    assert "not a limit" in chat.SYSTEM_PROMPT and "variables" in chat.SYSTEM_PROMPT


# ─── project context (project.py, docs/PROJECT.md) ─────────────────────────

def test_argv_loads_the_project_prompt_file_and_skills_folder(monkeypatch):
    async def go():
        with_peers(monkeypatch)
        project.set_project("dA", {"context": "Status bar is always an instance.",
                                   "skills": {"status-bar": "# Fix status bars\nSwap detached ones."}}, mine=True)
        argv, _ = fresh("dA")._argv()
        prompt_file = Path(argv[argv.index("--append-system-prompt-file") + 1])
        assert "Status bar is always an instance." in prompt_file.read_text(encoding="utf-8")
        skills = Path(argv[argv.index("--add-dir") + 1]) / ".claude" / "skills"
        assert (skills / "status-bar" / "SKILL.md").read_text(encoding="utf-8").startswith("---\nname: status-bar")
        rest = argv[argv.index("--add-dir") + 2:]
        assert not rest or rest[0].startswith("--")    # --add-dir takes several values: nothing else may follow
    run(go())


def test_project_change_restarts_claude_and_keeps_the_session(chat_env):
    async def go():
        async with bridge_client() as c:
            await send(c, "dA", "say a")
            await idle_with(c, "dA", 1)
            project.set_project("dA", {"context": "Use the CV/Tokens collection."}, mine=True)
            await send(c, "dA", "say b")
            await idle_with(c, "dA", 2)
            await send(c, "dA", "say c")       # nothing changed: same process
            await idle_with(c, "dA", 3)
        first, second = starts(chat_env)
        assert second["argv"][second["argv"].index("--resume") + 1] == first["session"]
        f = Path(second["argv"][second["argv"].index("--append-system-prompt-file") + 1])
        assert "CV/Tokens" in f.read_text(encoding="utf-8")
    run(go())


def test_take_remember_takes_the_facts_out():
    text, facts = chat.take_remember("Done.\n```remember\nStatus bar is an instance\n\n  8 px   grid\nthree\nfour\n```\n")
    assert text == "Done." and facts == ["Status bar is an instance", "8 px grid", "three"]
    assert chat.take_remember("plain") == ("plain", [])


def test_argv_keeps_the_designers_own_claude_setup_out(monkeypatch):
    with_peers(monkeypatch)
    argv, _ = fresh("dA")._argv()
    assert argv[argv.index("--setting-sources") + 1] == "project,local"
    project.set_own_setup(True)
    argv, _ = fresh("dA")._argv()
    assert "--setting-sources" not in argv


def test_remembered_marks_the_message(chat_env):
    async def go():
        s = chat.session("dA")
        m = await s.add("claude", "Done.", remember=["Status bar is an instance"])
        assert await chat.remembered("dA", {"mid": m["id"], "i": 0, "how": "proj"}) is True
        assert chat.session("dA").find(m["id"])["remembered"] == {"0": "proj"}
        assert await chat.remembered("dA", {"mid": m["id"], "i": 5, "how": "proj"}) is False
        assert await chat.remembered("dA", {"mid": m["id"], "i": 0, "how": "evil"}) is False
        chat.reset()
        assert chat.session("dA").find(m["id"])["remembered"] == {"0": "proj"}   # kept on disk
    run(go())


def test_argv_turns_the_prompt_snapshot_off_and_falls_back_on_an_older_claude(monkeypatch):
    with_peers(monkeypatch)
    project.set_project("dA", {"context": "Use CV/Tokens."}, mine=True)
    argv, _ = fresh("dA")._argv()
    assert argv[argv.index("--system-prompt-snapshot") + 1] == "off"   # a resume picks up a new context
    monkeypatch.setattr(chat, "CLAUDE_HELP", "--add-dir")             # an older Claude Code
    argv, _ = fresh("dA")._argv()
    for flag in ("--system-prompt-snapshot", "--append-system-prompt-file", "--setting-sources", "--settings"):
        assert flag not in argv
    assert "Use CV/Tokens." in argv[argv.index("--append-system-prompt") + 1]


def test_reserved_skill_names_cover_the_chat_commands():
    assert chat.CLEAR_COMMANDS | chat.TERMINAL_COMMANDS | chat.LOCKED_COMMANDS <= project.RESERVED


def test_a_skill_command_runs_with_the_selection(chat_env):
    async def go():
        project.set_project("dA", {"skills": {"status-bar": "# Fix status bars"}}, mine=True)
        ctx = {"page": {"id": "1:1", "name": "Trips"}, "sel": [{"id": "2:2", "name": "Card", "type": "FRAME"}], "more": 0, "in": []}
        async with bridge_client() as c:
            await send(c, "dA", "/status-bar on the selection", context=ctx)
            await idle_with(c, "dA", 1)
        sent = stdin_msgs(chat_env)[-1]["message"]["content"]
        text = sent if isinstance(sent, str) else " ".join(b.get("text", "") for b in sent)
        assert text.startswith("/status-bar on the selection")           # the command first
        assert '"Card" FRAME 2:2' in text                                 # the selection with it
    run(go())


def test_system_prompt_explains_the_pen():
    assert "pen busy" in chat.SYSTEM_PROMPT and "re-read" in chat.SYSTEM_PROMPT


# ─── chats.py: many chats per file ────────────────────────────────────────

def _legacy(doc="dL"):
    msgs = [{"id": 1, "from": "me", "text": "Đổi tên layer trong Settings theo quy ước", "t": 1},
            {"id": 2, "from": "claude", "text": "ok", "t": 2}]
    chat._write_json(chat.DATA_DIR / "history" / f"{doc}.json", {"next_id": 3, "messages": msgs})
    chat._write_json(chat.DATA_DIR / "sessions.json", {doc: "S", "other": "X"})
    chat._write_json(chat.DATA_DIR / "sessions-codex.json", {doc: "T"})
    return doc, msgs


def test_new_file_gets_no_chat_until_one_is_made(chat_env):
    ix = chats.Index(chat.DATA_DIR, "dN")
    ix.ensure()
    assert ix.chats == [] and ix.current is None


def test_create_names_and_lists_chats(chat_env):
    ix = chats.Index(chat.DATA_DIR, "dC")
    a, b = ix.create(""), ix.create("")
    assert chats.valid_chat(a["id"]) and chats.valid_chat(b["id"]) and a["id"] != b["id"]
    assert [c["id"] for c in ix.chats] == [b["id"], a["id"]]
    assert ix.current == b["id"]
    assert set(a) == {"id", "title", "created", "updated", "done_at", "seen_at", "stopped", "ok", "mode", "level", "ctx"}


def test_title_from_first_words():
    assert chats.title_from("Đổi tên layer trong Settings theo quy ước") == "Đổi tên layer trong Settings theo"
    long = chats.title_from("a" * 60)
    assert long.endswith("…") and len(long) <= chats.TITLE_MAX + 1
    assert chats.title_from("hi there") == "hi there"


def test_legacy_history_becomes_the_first_chat(chat_env):
    doc, msgs = _legacy()
    ix = chats.Index(chat.DATA_DIR, doc)
    ix.ensure()
    assert len(ix.chats) == 1
    cid = ix.chats[0]["id"]
    assert json.loads(ix.history_file(cid).read_text(encoding="utf-8"))["messages"] == msgs
    assert not (chat.DATA_DIR / "history" / f"{doc}.json").exists()
    for name, sid in (("sessions.json", "S"), ("sessions-codex.json", "T")):
        data = json.loads((chat.DATA_DIR / name).read_text())
        assert data[f"{doc}:{cid}"] == sid and doc not in data
    assert json.loads((chat.DATA_DIR / "sessions.json").read_text())["other"] == "X"
    assert ix.chats[0]["title"] == chats.title_from(msgs[0]["text"])
    assert chats.Index(chat.DATA_DIR, doc).chats[0]["id"] == cid


def test_interrupted_migration_is_finished_not_repeated(chat_env):
    doc, msgs = _legacy()
    (chat.DATA_DIR / "history" / doc).mkdir()
    (chat.DATA_DIR / "history" / doc / "cdeadbeef.json").write_text("{}")   # copied, index never written
    ix = chats.Index(chat.DATA_DIR, doc)
    ix.ensure()
    ix.ensure()
    assert len(ix.chats) == 1
    assert json.loads(ix.history_file(ix.chats[0]["id"]).read_text())["messages"] == msgs
    # killed after the index but before the sessions rename and the delete
    doc2, _ = _legacy("dM")
    first = chats.Index(chat.DATA_DIR, doc2)
    first.ensure()
    chat._write_json(chat.DATA_DIR / "sessions.json", {doc2: "S"})
    chat._write_json(chat.DATA_DIR / "history" / f"{doc2}.json", {"messages": msgs})
    again = chats.Index(chat.DATA_DIR, doc2)
    again.ensure()
    assert len(again.chats) == 1
    assert json.loads((chat.DATA_DIR / "sessions.json").read_text())[f"{doc2}:{again.chats[0]['id']}"] == "S"


def test_delete_removes_the_chat_and_its_history(chat_env):
    ix = chats.Index(chat.DATA_DIR, "dD")
    a, b = ix.create("a"), ix.create("b")
    chat._write_json(ix.history_file(b["id"]), {"messages": []})
    assert ix.delete(b["id"]) is True
    assert not ix.history_file(b["id"]).exists()
    assert ix.current == a["id"]
    assert ix.delete(a["id"]) and ix.current is None
    assert ix.delete(a["id"]) is False


def test_index_survives_a_reload(chat_env):
    ix = chats.Index(chat.DATA_DIR, "dR")
    a = ix.create("one")
    b = ix.create("two")
    ix.touch(a["id"], ok=True)
    ix.set_current(a["id"])
    again = chats.Index(chat.DATA_DIR, "dR")
    assert [(c["id"], c["title"]) for c in again.chats] == [(b["id"], "two"), (a["id"], "one")]
    assert again.current == a["id"] and again.get(a["id"])["ok"] is True


def test_bad_chat_ids_are_refused():
    assert not chats.valid_chat("../x") and not chats.valid_chat("C12345678") and not chats.valid_chat(None)
    with pytest.raises(ValueError):
        chats.Index(Path("/nonexistent"), "d").history_file("../x")


def test_create_before_ensure_never_drops_legacy_history(chat_env):
    doc, msgs = _legacy("dE")
    ix = chats.Index(chat.DATA_DIR, doc)
    ix.create("new")
    ix.ensure()
    held = [c["id"] for c in ix.chats
            if ix.history_file(c["id"]).exists()
            and json.loads(ix.history_file(c["id"]).read_text())["messages"] == msgs]
    assert len(held) == 1


def test_tail_of_migration_copies_when_history_is_missing(chat_env):
    doc, msgs = _legacy("dT")
    cid = "c0000abcd"
    chats._write_json(chat.DATA_DIR / "history" / doc / "index.json",
                      {"current": cid, "chats": [{"id": cid, "title": "x", "created": 1, "updated": 1,
                                                   "done_at": None, "seen_at": None, "stopped": False, "ok": None}]})
    legacy = chat.DATA_DIR / "history" / f"{doc}.json"
    assert legacy.exists()
    ix = chats.Index(chat.DATA_DIR, doc)        # the interrupted migration finishes here
    assert json.loads(ix.history_file(cid).read_text())["messages"] == msgs
    assert not legacy.exists()


def test_delete_forgets_the_chats_sessions(chat_env):
    ix = chats.Index(chat.DATA_DIR, "dS")
    a = ix.create("a")
    for name in ("sessions.json", "sessions-codex.json"):
        chat._write_json(chat.DATA_DIR / name, {f"dS:{a['id']}": "S", "dS:c00000000": "K"})
    ix.delete(a["id"])
    for name in ("sessions.json", "sessions-codex.json"):
        assert json.loads((chat.DATA_DIR / name).read_text()) == {"dS:c00000000": "K"}


def test_bad_doc_is_refused(chat_env):
    with pytest.raises(ValueError):
        chats.Index(chat.DATA_DIR, "../x")


# ─── one session per chat ─────────────────────────────────────────────────

async def post(c, path, **body):
    r = await c.post(path, json=body, headers=PLUGIN)
    return r.status, await r.json()


async def new_chat(c, doc, **kw):
    status, out = await post(c, "/chat/new", doc=doc, **kw)
    assert status == 200
    return out["chat"]


async def chat_list(c, doc):
    r = await c.get("/chat/list", params={"doc": doc}, headers=PLUGIN)
    assert r.status == 200
    return (await r.json())["chats"]


async def chat_idle(c, doc, cid, n_claude):
    async def ok():
        r = await c.get("/chat", params={"doc": doc, "chat": cid}, headers=PLUGIN)
        h = await r.json()
        if h["busy"] or len([m for m in h["messages"] if m["from"] == "claude"]) < n_claude:
            return None
        h["messages"] = [m for m in h["messages"] if m["from"] != "turn"]
        return h
    return await until(ok, what="chat idle with its answer")


def test_two_chats_on_one_file_have_two_sessions(chat_env):
    async def go():
        async with bridge_client() as c:
            a, b = await new_chat(c, "dA"), await new_chat(c, "dA")
            assert a != b
            await post(c, "/chat/send", doc="dA", chat=a, text="say from a")
            await post(c, "/chat/send", doc="dA", chat=b, text="say from b")
            ha, hb = await chat_idle(c, "dA", a, 1), await chat_idle(c, "dA", b, 1)
            assert [m["text"] for m in ha["messages"]] == ["say from a", "from a"]
            assert [m["text"] for m in hb["messages"]] == ["say from b", "from b"]
        s = starts(chat_env)
        assert len(s) == 2
        assert {x["env"]["FIGMOSHA_AGENT"] for x in s} == {f"chat:{a}", f"chat:{b}"}
        assert s[0]["session"] != s[1]["session"]
    run(go())


def test_send_without_chat_goes_to_the_current_chat(chat_env):
    async def go():
        async with bridge_client() as c:       # an old plugin: it never sends "chat"
            for i in range(3):
                assert (await send(c, "dA", f"say r{i}"))[0] == 200
                await idle_with(c, "dA", i + 1)
            rows = await chat_list(c, "dA")
            assert len(rows) == 1
            h = await chat_idle(c, "dA", rows[0]["id"], 3)
            assert [m["from"] for m in h["messages"]].count("me") == 3
            assert rows[0]["title"]          # named after its first message
    run(go())


def test_events_carry_their_chat_id(chat_env):
    async def go():
        async with bridge_client() as c:
            async with Tab(c, "dA") as t:
                cid = await new_chat(c, "dA")
                before = len(t.frames)
                await post(c, "/chat/send", doc="dA", chat=cid, text="say hi")
                await chat_idle(c, "dA", cid, 1)
                await asyncio.sleep(0.1)
                frames = t.frames[before:]
                assert {"message", "busy"} <= {f["event"]["kind"] for f in frames}
                assert all(f["chat"] == cid for f in frames if f["event"]["kind"] not in ("chats", "phase"))
                assert all(f["chat"] == cid for f in frames if f["event"]["kind"] == "phase")
    run(go())


def test_rename_and_delete_over_http(chat_env):
    async def go():
        async with bridge_client() as c:
            a, b = await new_chat(c, "dA"), await new_chat(c, "dA", title="second")
            assert (await post(c, "/chat/rename", doc="dA", chat=a, title="Banner work"))[0] == 200
            assert {r["id"]: r["title"] for r in await chat_list(c, "dA")} == {a: "Banner work", b: "second"}
            assert (await post(c, "/chat/delete", doc="dA", chat=a))[0] == 200
            assert [r["id"] for r in await chat_list(c, "dA")] == [b]
            r = await c.get("/chat", params={"doc": "dA", "chat": a}, headers=PLUGIN)
            assert r.status == 400 and (await r.json())["error"] == chat.BAD_CHAT
    run(go())


def test_delete_of_a_busy_chat_stops_it_first(chat_env):
    async def go():
        async with bridge_client() as c:
            cid = await new_chat(c, "dA")
            await post(c, "/chat/send", doc="dA", chat=cid, text="hold busy")
            await until(lambda: chat.SESSIONS.get(("dA", cid)) and chat.SESSIONS[("dA", cid)].sent, what="turn held")
            proc = chat.SESSIONS[("dA", cid)].proc
            assert (await post(c, "/chat/delete", doc="dA", chat=cid))[0] == 200
            assert ("dA", cid) not in chat.SESSIONS and proc.returncode is not None
            assert await chat_list(c, "dA") == []
            release(chat_env)
    run(go())


def test_unknown_chat_id_is_refused(chat_env):
    async def go():
        async with bridge_client() as c:
            for path, extra in (("/chat/send", {"text": "say x"}), ("/chat/stop", {}), ("/chat/seen", {}),
                                ("/chat/rename", {"title": "t"}), ("/chat/delete", {})):
                status, out = await post(c, path, doc="dA", chat="c00000000", **extra)
                assert status == 400 and out["error"] == chat.BAD_CHAT, path
            assert await chat_list(c, "dA") == [] and starts(chat_env) == []
    run(go())


def test_resume_uses_that_chats_session(chat_env):
    async def go():
        async with bridge_client() as c:
            a, b = await new_chat(c, "dA"), await new_chat(c, "dA")
            await post(c, "/chat/send", doc="dA", chat=a, text="say a")
            await post(c, "/chat/send", doc="dA", chat=b, text="say b")
            await chat_idle(c, "dA", a, 1)
            await chat_idle(c, "dA", b, 1)
        sid = {x["env"]["FIGMOSHA_AGENT"]: x["session"] for x in starts(chat_env)}
        chat.reset()        # a bridge restart
        async with bridge_client() as c:
            await post(c, "/chat/send", doc="dA", chat=b, text="say again")
            await chat_idle(c, "dA", b, 2)
        last = starts(chat_env)[-1]
        assert last["argv"][-2:] == ["--resume", sid[f"chat:{b}"]] and sid[f"chat:{a}"] != sid[f"chat:{b}"]
    run(go())


def test_plugin_manages_chats_over_the_socket(chat_env):
    async def go():
        async with bridge_client() as c:
            async with Tab(c, "dA") as t:
                await t.ws.send_str(json.dumps({"type": "chat-new", "title": "one"}))
                ev = await until(lambda: next((e for e in t.events if e["kind"] == "chats"), None), what="list")
                cid = ev["current"]
                await t.ws.send_str(json.dumps({"type": "chat-rename", "chat": cid, "title": "uno"}))
                await until(lambda: [e for e in t.events if e["kind"] == "chats"][-1]["chats"][0]["title"] == "uno")
                await t.ws.send_str(json.dumps({"type": "chat-delete", "chat": "c00000000"}))
                await until(lambda: any(e["kind"] == "refused" and e["error"] == chat.BAD_CHAT for e in t.events))
                await t.ws.send_str(json.dumps({"type": "chat-load", "chat": cid}))
                ev = await until(lambda: next((e for e in t.events if e["kind"] == "history"), None), what="history")
                assert [f["chat"] for f in t.frames if f["event"]["kind"] == "history"] == [cid]
    run(go())


def test_chat_list_answers_this_tab_with_the_list_and_the_agent(chat_env):
    async def go():
        async with bridge_client() as c:
            async with Tab(c, "dA") as t, Tab(c, "dA") as other:
                await t.ws.send_str(json.dumps({"type": "chat-list"}))
                await until(lambda: {"chats", "settings"} <= set(t.kinds()), what="list and settings")
                ev = next(e for e in t.events if e["kind"] == "settings")
                assert ev["providers"] and ev["settings"]["provider"]
                assert other.kinds() == []
    run(go())


def test_chat_new_tells_the_requesting_tab_which_chat_opened(chat_env):
    async def go():
        async with bridge_client() as c:
            async with Tab(c, "dA") as t, Tab(c, "dA") as other:
                await t.ws.send_str(json.dumps({"type": "chat-new", "title": "one"}))
                await until(lambda: any(e["kind"] == "opened" for e in t.events), what="opened")
                f = next(f for f in t.frames if f["event"]["kind"] == "opened")
                cid = chat.index("dA").current
                assert f["chat"] == cid and f["event"]["chat"] == cid
                await until(lambda: "chats" in other.kinds(), what="list on the other tab")
                assert "opened" not in other.kinds()
    run(go())


def test_pen_label_is_the_chat_title(chat_env):
    ix = chat.index("dP")
    cid = ix.create("")["id"]
    assert chat.label_of("dP", f"chat:{cid}") == f"chat:{cid}"        # no title yet: the id
    ix.rename(cid, "Banner work")
    assert chat.label_of("dP", f"chat:{cid}") == "Banner work"
    assert chat.label_of("dP", "chat:c00000000") == "chat:c00000000"  # unknown chat
    assert chat.label_of("", f"chat:{cid}") == f"chat:{cid}"          # no doc id


def test_exec_from_a_chat_holds_the_pen_under_the_chat_title(chat_env):
    async def go():
        async with bridge_client() as c:
            async with Tab(c, "dP"):
                cid = await new_chat(c, "dP", title="Banner work")
                live = chat.session("dP", cid)
                live.busy = live.picked = True              # a turn is on
                job = asyncio.create_task(c.post("/exec", json={
                    "code": "1", "timeout": 2, "agent": f"chat:{cid}"}))
                holder = await until(lambda: bridge.pen.get("doc:dP").state()["holder"], what="pen taken")
                assert holder["id"] == f"chat:{cid}" and holder["label"] == "Banner work"
                job.cancel()
    run(go())


def test_send_during_a_delete_is_refused_and_leaves_no_session(chat_env):
    async def go():
        async with bridge_client() as c:
            try:
                cid = await new_chat(c, "dA")
                await post(c, "/chat/send", doc="dA", chat=cid, text="hold busy")
                await until(lambda: cur("dA") and cur("dA").sent, what="turn held")
                gone = asyncio.create_task(post(c, "/chat/delete", doc="dA", chat=cid))
                await until(lambda: ("dA", cid) not in chat.SESSIONS, what="the delete began")
                status, out = await asyncio.wait_for(post(c, "/chat/send", doc="dA", chat=cid, text="say late"), 5)
                assert status == 400 and out["error"] == chat.BAD_CHAT
                assert (await asyncio.wait_for(gone, 5))[0] == 200
                assert ("dA", cid) not in chat.SESSIONS and not [s for s in chat.SESSIONS if s[0] == "dA"]
                assert not (chat.DATA_DIR / "history" / "dA" / f"{cid}.json").exists()
            finally:
                release(chat_env)
    run(go())


def test_chat_send_over_the_socket_without_chat_uses_the_current_chat(chat_env):
    async def go():
        async with bridge_client() as c:
            async with Tab(c, "dA") as t:
                for i in range(3):
                    await t.ws.send_str(json.dumps({"type": "chat-send", "text": f"say s{i}"}))
                    await idle_with(c, "dA", i + 1)
                rows = await chat_list(c, "dA")
                assert len(rows) == 1
                other = await new_chat(c, "dA")            # now current
                await t.ws.send_str(json.dumps({"type": "chat-send", "chat": rows[0]["id"], "text": "say old"}))
                await chat_idle(c, "dA", rows[0]["id"], 4)
                await t.ws.send_str(json.dumps({"type": "chat-send", "text": "say new"}))
                h = await chat_idle(c, "dA", other, 1)
                assert [m["text"] for m in h["messages"]] == ["say new", "new"]
                assert len(await chat_list(c, "dA")) == 2
    run(go())


def test_chat_stop_over_the_socket_targets_the_given_or_current_chat(chat_env):
    async def go():
        async with bridge_client() as c:
            async with Tab(c, "dA") as t:
                a, b = await new_chat(c, "dA"), await new_chat(c, "dA")      # b is current
                for cid in (a, b):
                    await t.ws.send_str(json.dumps({"type": "chat-send", "chat": cid, "text": "slow"}))
                    await until(lambda: chat.SESSIONS.get(("dA", cid)) and chat.SESSIONS[("dA", cid)].sent)
                await t.ws.send_str(json.dumps({"type": "chat-stop", "chat": a}))
                await until(lambda: not chat.SESSIONS[("dA", a)].busy, what="a stopped")
                assert chat.SESSIONS[("dA", b)].busy
                await t.ws.send_str(json.dumps({"type": "chat-stop"}))          # the current chat
                await until(lambda: not chat.SESSIONS[("dA", b)].busy, what="b stopped")
    run(go())


# ─── states, phases, run slots, pen handover ──────────────────────────────

def _entry(**kw):
    return {"id": "c00000001", "title": "t", "created": 1, "updated": 1, "done_at": None,
            "seen_at": None, "stopped": False, "ok": None, **kw}


def _live(**kw):
    return {"busy": False, "holding": False, "pen_wait": False, "slot_wait": False, **kw}


ME = {"id": 1, "from": "me", "text": "x"}
ASK = {"id": 2, "from": "claude", "text": "?", "questions": ["which?"]}
SAY = {"id": 2, "from": "claude", "text": "ok"}
BAD = {"id": 3, "from": "system", "text": "boom", "error": True}
TURN = {"id": 4, "from": "turn", "steps": [], "ms": 0, "end": "done"}


@pytest.mark.parametrize("msgs,live,entry,want", [
    ([], _live(), _entry(), "idle"),
    ([ME, SAY], _live(busy=True), _entry(), "running"),
    ([ME], _live(busy=True, holding=True), _entry(), "holding"),
    ([ME], _live(busy=True, pen_wait=True), _entry(), "queued_pen"),
    ([ME], _live(busy=True, slot_wait=True), _entry(), "queued_slot"),
    ([ME, ASK], _live(), _entry(), "needs_you"),
    ([ME, ASK, {"id": 3, "from": "me", "text": "a"}], _live(), _entry(), "idle"),
    ([ME, {**SAY, "remember": ["a", "b"], "remembered": {"0": "proj"}}], _live(), _entry(), "needs_you"),
    ([ME, {**SAY, "remember": ["a", "b"], "remembered": {"0": "proj", "1": "skip"}}], _live(), _entry(), "idle"),
    ([ME, BAD], _live(), _entry(), "error"),
    ([ME, BAD, ME], _live(), _entry(), "idle"),
    ([ME, SAY], _live(), _entry(done_at=10, seen_at=5, ok=True), "done_unseen"),
    ([ME, SAY], _live(), _entry(done_at=10, ok=True), "done_unseen"),
    ([ME, SAY], _live(), _entry(done_at=10, seen_at=10, ok=True), "idle"),
    ([ME, SAY], _live(), _entry(done_at=10, stopped=True), "stopped"),
    # priority clashes
    ([ME, ASK], _live(), _entry(done_at=10, seen_at=5, ok=True), "needs_you"),     # beats done_unseen
    ([ME, BAD], _live(), _entry(stopped=True), "error"),                           # beats stopped
    ([ME, BAD], _live(), _entry(done_at=10, seen_at=5), "error"),                  # beats done_unseen
    ([ME, ASK, TURN], _live(), _entry(), "needs_you"),                             # a turn record is no reply
    ([ME, {**SAY, "plan": ["a", "b"], "plan_state": "pending"}], _live(), _entry(), "needs_you"),      # a plan waits for the designer
    ([ME, {**SAY, "plan": ["a"], "plan_state": "pending"}, TURN], _live(), _entry(done_at=10, seen_at=5, ok=True), "needs_you"),
    ([ME, {**SAY, "plan": ["a"], "plan_state": "pending"}, SAY], _live(), _entry(), "needs_you"),    # more text after the plan
    ([ME, {**SAY, "plan": ["a"], "plan_state": "pending"}, ME, SAY], _live(), _entry(), "idle"),     # the designer wrote since
    ([ME, {**SAY, "plan": ["a"], "plan_state": "approved"}], _live(), _entry(), "idle"),
    ([ME, {**SAY, "plan": ["a"], "plan_state": "replaced"}], _live(), _entry(), "idle"),
    ([ME, {**SAY, "plan": ["a"], "plan_state": "pending"}, {"id": 5, "from": "me", "text": "tweak"}], _live(), _entry(), "idle"),
    ([ME, {**SAY, "plan": ["a"], "plan_state": "pending"}], _live(busy=True), _entry(), "running"),   # busy: no needs_you
    ([ME, BAD, TURN], _live(), _entry(), "error"),
    ([ME, ASK], _live(busy=True, holding=True), _entry(), "holding"),              # busy: no needs_you
    ([ME], _live(busy=True, holding=True, slot_wait=True), _entry(), "holding"),   # beats the waits
    ([ME], _live(busy=True, pen_wait=True, slot_wait=True), _entry(), "queued_pen"),
])
def test_state_of(msgs, live, entry, want):
    assert chats.state_of(entry, msgs, live) == want


def test_a_full_turn_record_keeps_its_terminal_step(chat_env):
    s = chat.session("dT", chat.index("dT").create("")["id"])
    for end, stopping in (("stopped", True), ("error", False)):
        s._rec_start()
        for i in range(chat.TURN_STEPS + 5):
            s._rec_add({"k": "done", "text": f"s{i}", "ms": 0})
        s.stopping = stopping
        rec = s._rec_finish("boom\nmore" if end == "error" else None)
        assert rec["end"] == end
        assert len(rec["steps"]) == chat.TURN_STEPS
        assert rec["steps"][-1]["k"] == end
        assert rec["steps"][0]["text"] == "s0"


def test_a_pen_wait_becomes_a_pen_step_naming_the_holder(chat_env, monkeypatch):
    s = chat.session("dT", chat.index("dT").create("")["id"])
    monkeypatch.setattr(s, "pen_info", lambda: {"holder": "Audit autolayout", "position": 1})
    s._rec_start()
    s._rec_pen("pen_wait")
    s.rec["pen_at"] -= 14000
    s._rec_pen("pen_held")
    rec = s._rec_finish(None)
    assert [(x["k"], x["text"]) for x in rec["steps"]] == [("pen", "Audit autolayout")]
    assert 13000 <= rec["steps"][0]["ms"] < 20000


def test_a_codex_turn_record_has_the_same_shape(chat_env):
    s = chat.session("dT", chat.index("dT").create("")["id"])

    async def go():
        s._rec_start()
        s.rec["t0"] -= 2300
        await s._codex_activity("Read naming rules")
        await s._codex_activity("Moved 3 frames")
        return s._rec_finish(None)

    rec = asyncio.run(go())
    assert [x["k"] for x in rec["steps"]] == ["thought", "done", "done"]
    assert rec["steps"][0]["text"] == "" and rec["steps"][0]["ms"] >= 2300
    assert [x["text"] for x in rec["steps"][1:]] == ["Read naming rules", "Moved 3 frames"]
    assert rec["end"] == "done" and rec["ms"] >= 2300


def run_for(coro, seconds=30):
    """A test that holds turns fails fast instead of hanging the suite."""
    asyncio.run(asyncio.wait_for(coro, seconds))


def point_fake_at(c, monkeypatch):
    """The fake claude POSTs its execs to this bridge."""
    monkeypatch.setenv("FAKE_BRIDGE", str(c.make_url("")).rstrip("/"))


def last_chats(t):
    return next((e for e in reversed(t.events) if e["kind"] == "chats"), None)


def states(t):
    ev = last_chats(t)
    return {r["id"]: r["state"] for r in ev["chats"]} if ev else {}


def test_fourth_running_chat_waits_for_a_slot(chat_env):
    async def go():
        async with bridge_client() as c:
            async with Tab(c, "dA") as t:
                try:
                    ids = [await new_chat(c, "dA") for _ in range(4)]
                    for cid in ids:
                        await post(c, "/chat/send", doc="dA", chat=cid, text="hold x")
                    await until(lambda: sum(1 for i in ids if chat.SESSIONS[("dA", i)].sent) == 3, what="3 turns held")
                    await until(lambda: sorted(states(t).values()) == ["queued_slot", "running", "running", "running"],
                                what="3 running, 1 queued_slot")
                    assert last_chats(t)["running"] == 3
                    waiting = next(i for i, st in states(t).items() if st == "queued_slot")
                    release(chat_env)
                    await until(lambda: states(t).get(waiting) == "running", what="the 4th runs")
                    assert sum(1 for st in states(t).values() if st == "running") <= 3
                finally:
                    release(chat_env)
    run_for(go())


def test_pen_is_released_when_the_turn_ends(chat_env, monkeypatch):
    async def go():
        async with bridge_client() as c:
            async with Tab(c, "docP01", answer=True) as t:
                try:
                    point_fake_at(c, monkeypatch)
                    cid = await new_chat(c, "docP01", title="Banner work")
                    await post(c, "/chat/send", doc="docP01", chat=cid, text="EXECHOLD: 1")
                    pen = bridge.pen.get("doc:docP01")
                    holder = await until(lambda: pen.state()["holder"], what="the chat's exec took the pen")
                    assert holder["id"] == f"chat:{cid}"
                    await until(lambda: states(t).get(cid) == "holding", what="holding")
                    release(chat_env)
                    await chat_idle(c, "docP01", cid, 1)
                    await until(lambda: pen.state()["holder"] is None, what="the pen was handed back")
                    assert pen.state()["queue"] == []
                finally:
                    release(chat_env)
    run_for(go())


def test_handover_sends_commit_undo_to_every_tab(chat_env, monkeypatch):
    async def go():
        async with bridge_client() as c:
            async with Tab(c, "docP01", answer=True) as one, Tab(c, "docP01", answer=True) as two:
                point_fake_at(c, monkeypatch)
                cid = await new_chat(c, "docP01")
                await post(c, "/chat/send", doc="docP01", chat=cid, text="EXEC: 1")
                await chat_idle(c, "docP01", cid, 1)
                for t in (one, two):
                    await until(lambda t=t: {"type": "commit-undo"} in t.raw, what="commit-undo")
                # a turn that never touched the pen sends nothing
                before = [len([m for m in t.raw if m == {"type": "commit-undo"}]) for t in (one, two)]
                await post(c, "/chat/send", doc="docP01", chat=cid, text="say hi")
                await chat_idle(c, "docP01", cid, 2)
                assert [len([m for m in t.raw if m == {"type": "commit-undo"}]) for t in (one, two)] == before
    run_for(go())


def test_stop_while_waiting_for_the_pen_leaves_the_queue(chat_env, monkeypatch):
    async def go():
        async with bridge_client() as c:
            async with Tab(c, "docP01", answer=True) as t:
                try:
                    point_fake_at(c, monkeypatch)
                    a, b = await new_chat(c, "docP01", title="A"), await new_chat(c, "docP01", title="B")
                    await post(c, "/chat/send", doc="docP01", chat=a, text="EXECHOLD: 1")
                    pen = bridge.pen.get("doc:docP01")
                    await until(lambda: pen.state()["holder"], what="A holds the pen")
                    await post(c, "/chat/send", doc="docP01", chat=b, text="EXEC: 2")
                    await until(lambda: [e["id"] for e in pen.state()["queue"]] == [f"chat:{b}"], what="B queued")
                    await until(lambda: states(t).get(b) == "queued_pen", what="queued_pen")
                    await post(c, "/chat/stop", doc="docP01", chat=b)
                    await until(lambda: pen.state()["queue"] == [], what="B left the queue")
                    await until(lambda: states(t).get(b) == "stopped", what="stopped")
                    assert pen.state()["holder"]["id"] == f"chat:{a}"
                finally:
                    release(chat_env)
    run_for(go())


def test_phase_events_follow_the_turn(chat_env, monkeypatch):
    def phases(t, cid):
        return [f["event"] for f in t.frames if f.get("chat") == cid and f["event"]["kind"] == "phase"]

    async def go():
        async with bridge_client() as c:
            async with Tab(c, "docP01", answer=True) as t:
                try:
                    point_fake_at(c, monkeypatch)
                    a, b = await new_chat(c, "docP01", title="Alpha"), await new_chat(c, "docP01", title="Beta")
                    await post(c, "/chat/send", doc="docP01", chat=a, text="tool")
                    await chat_idle(c, "docP01", a, 1)
                    seq = []
                    for ev in phases(t, a):
                        if ev["phase"] is None:      # the turn's end
                            continue
                        if not seq or seq[-1] != ev["phase"]:
                            seq.append(ev["phase"])
                    assert seq == ["starting", "thinking", "tool", "writing"]
                    tool = next(e for e in phases(t, a) if e["phase"] == "tool")
                    assert tool["text"] == chat.activity_line(
                        {"type": "tool_use", "name": "Bash", "input": {"command": "dir", "description": "Перевіряю файл"}})
                    assert tool["pen"] is None and isinstance(tool["since"], int) and tool["since"] > 10**12
                    since = {e["phase"]: e["since"] for e in phases(t, a)}
                    assert since["thinking"] >= since["starting"]
                    # waiting for the pen carries who holds it and the place in line
                    await post(c, "/chat/send", doc="docP01", chat=a, text="EXECHOLD: 1")
                    await until(lambda: bridge.pen.get("doc:docP01").state()["holder"], what="A holds")
                    await post(c, "/chat/send", doc="docP01", chat=b, text="EXEC: 2")
                    wait = await until(lambda: next((e for e in phases(t, b) if e["phase"] == "pen_wait"), None),
                                       what="pen_wait phase")
                    assert wait["pen"] == {"holder": "Alpha", "position": 1}
                    # a window that opens this chat now gets the same phase in its history
                    n = len(t.frames)
                    await t.ws.send_str(json.dumps({"type": "chat-load", "chat": b}))
                    ev = await until(lambda: next((f["event"] for f in t.frames[n:] if f["event"]["kind"] == "history"), None),
                                     what="history of the waiting chat")
                    assert ev["phase"] == {k: v for k, v in wait.items() if k != "kind"}
                    held = await until(lambda: next((e for e in reversed(phases(t, a)) if e["phase"] == "pen_held"), None),
                                       what="pen_held phase")
                    assert held["pen"] is None
                finally:
                    release(chat_env)
    run_for(go())


def test_a_burst_of_changes_sends_the_first_at_once_and_the_rest_as_one(chat_env, monkeypatch):
    monkeypatch.setattr(chat, "NOTIFY_GAP", 0.03)      # a short gap: no real sleep over 100 ms
    tick, sent = {"n": 0}, []

    def changing(doc):
        tick["n"] += 1
        return {"kind": "chats", "current": None, "chats": [], "pen": None, "running": 0, "n": tick["n"]}

    async def record(doc, ev):                          # what the tabs would be sent, counted at the sender
        sent.append(ev["n"])
    monkeypatch.setattr(chat, "chats_event", changing)
    monkeypatch.setattr(chat, "_push_doc", record)

    async def go():
        for _ in range(20):
            await chat.notify("dA")
        assert len(sent) == 1                            # the first at once, before the gap ends
        await until(lambda: len(sent) == 2, what="the trailing event")
        await asyncio.sleep(chat.NOTIFY_GAP * 2)
        assert len(sent) == 2                            # twenty changes, two events
        assert sent[-1] == tick["n"]                     # the last one carries the latest state
        await chat.notify("dA")
        assert len(sent) == 3                            # a change after the quiet goes at once, not after a gap
    run_for(go())


# ─── mode and thinking level per chat ────────────────────────────────────

def argv_flag(start, name):
    argv = start["argv"]
    return argv[argv.index(name) + 1]


def test_new_chat_is_edit_and_follows_the_last_mode(chat_env):
    async def go():
        async with bridge_client() as c:
            c1 = await new_chat(c, "dA")
            assert {r["id"]: (r["mode"], r["level"]) for r in await chat_list(c, "dA")}[c1] == ("edit", None)
            status, _ = await post(c, "/chat/mode", doc="dA", chat=c1, mode="ask")
            assert status == 200
            c2 = await new_chat(c, "dA")
            rows = {r["id"]: r for r in await chat_list(c, "dA")}
            assert rows[c1]["mode"] == "ask" and rows[c2]["mode"] == "ask"
    run(go())


def test_old_entries_without_mode_read_as_edit(chat_env):
    ix = chat.index("dA")
    cid = ix.create()["id"]
    del ix.get(cid)["mode"], ix.get(cid)["level"]
    row = next(r for r in chat.chats_event("dA")["chats"] if r["id"] == cid)
    assert (row["mode"], row["level"]) == ("edit", None)


def test_level_picks_model_and_effort(chat_env):
    async def go():
        async with bridge_client() as c:
            cid = await new_chat(c, "dA")
            for n, (level, want) in enumerate([("fast", ("sonnet", "low")), ("deep", ("opus", "high")),
                                               (None, ("opus", "medium"))], 1):
                status, _ = await post(c, "/chat/mode", doc="dA", chat=cid, level=level)
                assert status == 200
                await post(c, "/chat/send", doc="dA", chat=cid, text="say hi")
                await chat_idle(c, "dA", cid, n)
                s = starts(chat_env)[-1]
                assert (argv_flag(s, "--model"), argv_flag(s, "--effort")) == want
    run(go())


def test_mode_change_restarts_claude_with_the_mode_prompt(chat_env):
    async def go():
        async with bridge_client() as c:
            cid = await new_chat(c, "dA")
            await post(c, "/chat/send", doc="dA", chat=cid, text="say one")
            await chat_idle(c, "dA", cid, 1)
            await post(c, "/chat/mode", doc="dA", chat=cid, mode="ask")
            await post(c, "/chat/send", doc="dA", chat=cid, text="say two")
            await chat_idle(c, "dA", cid, 2)
        first, second = starts(chat_env)
        assert chat.MODE_PROMPT["ask"] not in prompt_of(first)
        assert chat.MODE_PROMPT["ask"] in prompt_of(second) and "Ask mode" in prompt_of(second)
        assert "--resume" in second["argv"]
    run(go())


def test_mode_change_mid_turn_waits_for_the_next_turn(chat_env):
    async def go():
        async with bridge_client() as c:
            cid = await new_chat(c, "dA")
            await post(c, "/chat/mode", doc="dA", chat=cid, mode="ask")
            await post(c, "/chat/send", doc="dA", chat=cid, text="hold one")
            s = chat.SESSIONS[("dA", cid)]
            await until(lambda: s.sent, what="the turn reached claude")
            key = s._claude_key()
            status, _ = await post(c, "/chat/mode", doc="dA", chat=cid, mode="edit")
            assert status == 200
            assert s.turn_mode == "ask" and s._claude_key() == key        # this turn keeps its mode
            assert {r["id"]: r["mode"] for r in await chat_list(c, "dA")}[cid] == "edit"
            release(chat_env)
            await chat_idle(c, "dA", cid, 1)
            await post(c, "/chat/send", doc="dA", chat=cid, text="say two")
            await chat_idle(c, "dA", cid, 2)
            assert s.turn_mode == "edit"
        first, second = starts(chat_env)
        assert "Ask mode" in prompt_of(first) and "Ask mode" not in prompt_of(second)
    run(go())


def test_bad_mode_is_refused(chat_env):
    async def go():
        async with bridge_client() as c:
            cid = await new_chat(c, "dA")
            assert (await post(c, "/chat/mode", doc="dA", chat=cid, mode="yolo"))[0] == 400
            assert (await post(c, "/chat/mode", doc="dA", chat=cid, level="turbo"))[0] == 400
            assert (await post(c, "/chat/mode", doc="dA", chat="cdeadbeef", mode="ask"))[0] == 400
            assert {r["id"]: r["mode"] for r in await chat_list(c, "dA")}[cid] == "edit"
    run(go())


def test_chat_mode_over_the_socket_pushes_at_once(chat_env):
    async def go():
        async with bridge_client() as c:
            async with Tab(c, "dA") as t:
                cid = await new_chat(c, "dA")
                await t.ws.send_str(json.dumps({"type": "chat-mode", "chat": cid, "mode": "plan", "level": "deep"}))
                await until(lambda: any(r["id"] == cid and (r["mode"], r["level"]) == ("plan", "deep")
                                        for r in (last_chats(t) or {"chats": []})["chats"]), what="the mode push")
    run(go())


def test_seen_clears_done(chat_env):
    async def go():
        async with bridge_client() as c:
            cid = await new_chat(c, "dA")
            await post(c, "/chat/send", doc="dA", chat=cid, text="say hi")
            await chat_idle(c, "dA", cid, 1)
            rows = {r["id"]: r for r in await chat_list(c, "dA")}
            assert rows[cid]["state"] == "done_unseen"
            await post(c, "/chat/seen", doc="dA", chat=cid)
            assert {r["id"]: r["state"] for r in await chat_list(c, "dA")}[cid] == "idle"
    run_for(go())


def test_undo_note_names_the_later_writer(chat_env, monkeypatch):
    async def go():
        async with bridge_client() as c:
            async with Tab(c, "docP01", answer=True):
                point_fake_at(c, monkeypatch)
                a, b = await new_chat(c, "docP01", title="Alpha"), await new_chat(c, "docP01", title="Beta")
                quiet = await new_chat(c, "docP01", title="Quiet")
                for cid in (a, b):
                    await post(c, "/chat/send", doc="docP01", chat=cid, text="EXEC: 1")
                    await chat_idle(c, "docP01", cid, 1)
                await post(c, "/chat/send", doc="docP01", chat=quiet, text="say hi")
                await chat_idle(c, "docP01", quiet, 1)
                undo = {r["id"]: r["undo"] for r in await chat_list(c, "docP01")}
                assert undo == {a: {"after": "Beta"}, b: "mine", quiet: None}
    run_for(go())


def test_first_message_title_and_pen_changes_push_the_chats_event(chat_env):
    async def go():
        async with bridge_client() as c:
            async with Tab(c, "dA") as t:
                cid = await new_chat(c, "dA")
                await post(c, "/chat/send", doc="dA", chat=cid, text="say hello there")
                await until(lambda: any(r["title"] == "say hello there" for e in t.events if e["kind"] == "chats"
                                        for r in e["chats"]), what="the title in a chats event")
                ev = last_chats(t)
                assert set(ev) >= {"kind", "chats", "pen", "running"} and "writes" not in ev["pen"]
                assert set(ev["chats"][0]) >= {"id", "title", "updated", "state", "phase", "undo"}
    run_for(go())


def watch_pen(doc_key):
    """Every holder id the pen has had, in order (the bridge's own pen listener sees the same)."""
    seen = []
    bridge.pen.on_change(lambda key, st: seen.append((st["holder"] or {}).get("id")) if key == doc_key else None)
    return seen


@pytest.mark.parametrize("how", ["delete", "stop"])
def test_ending_a_chat_that_holds_the_pen_frees_it_for_the_next(chat_env, monkeypatch, how):
    async def go():
        async with bridge_client() as c:
            async with Tab(c, "docP01", answer=True):
                try:
                    point_fake_at(c, monkeypatch)
                    seen = watch_pen("doc:docP01")
                    a, b = await new_chat(c, "docP01", title="A"), await new_chat(c, "docP01", title="B")
                    await post(c, "/chat/send", doc="docP01", chat=a, text="EXECHOLD: 1")
                    pen = bridge.pen.get("doc:docP01")
                    await until(lambda: pen.state()["holder"], what="A holds")
                    await post(c, "/chat/send", doc="docP01", chat=b, text="EXEC: 2")
                    await until(lambda: [e["id"] for e in pen.state()["queue"]] == [f"chat:{b}"], what="B queued")
                    assert (await post(c, f"/chat/{how}", doc="docP01", chat=a))[0] == 200
                    await until(lambda: f"chat:{b}" in seen, what="B got the pen")
                    await chat_idle(c, "docP01", b, 1)
                    await until(lambda: pen.state()["holder"] is None and pen.state()["queue"] == [], what="pen free")
                finally:
                    release(chat_env)
    run_for(go())


def test_stop_while_waiting_for_a_slot_leaves_cleanly(chat_env):
    async def go():
        async with bridge_client() as c:
            async with Tab(c, "dA") as t:
                try:
                    ids = [await new_chat(c, "dA") for _ in range(4)]
                    for cid in ids:
                        await post(c, "/chat/send", doc="dA", chat=cid, text="hold x")
                    await until(lambda: sorted(states(t).values()) == ["queued_slot", "running", "running", "running"],
                                what="one queued_slot")
                    waiting = next(i for i, st in states(t).items() if st == "queued_slot")
                    await post(c, "/chat/stop", doc="dA", chat=waiting)
                    await until(lambda: states(t).get(waiting) == "stopped", what="stopped")
                    assert not chat.SESSIONS[("dA", waiting)].busy and not chat.SESSIONS[("dA", waiting)].sent
                    def three_done():
                        release(chat_env)                  # keep letting the holds go until all are out
                        return sum(1 for st in states(t).values() if st == "done_unseen") == 3
                    await until(three_done, what="3 done")
                    assert chat._slots("dA")._value == chat.MAX_RUNNING
                    await post(c, "/chat/send", doc="dA", chat=waiting, text="say again")
                    await chat_idle(c, "dA", waiting, 1)
                finally:
                    release(chat_env)
    run_for(go())


def test_slot_is_released_after_a_crashed_agent_turn(chat_env):
    async def go():
        async with bridge_client() as c:
            ids = [await new_chat(c, "dA") for _ in range(4)]
            for cid in ids[:3]:
                await post(c, "/chat/send", doc="dA", chat=cid, text="crash")
            for cid in ids[:3]:
                await until(lambda cid=cid: not chat.SESSIONS[("dA", cid)].busy, what="crashed turn over")
            assert chat._slots("dA")._value == chat.MAX_RUNNING
            await post(c, "/chat/send", doc="dA", chat=ids[3], text="say fine")
            await chat_idle(c, "dA", ids[3], 1)
    run_for(go())


def test_phase_is_null_when_the_turn_ends(chat_env):
    async def go():
        async with bridge_client() as c:
            async with Tab(c, "dA") as t:
                cid = await new_chat(c, "dA")
                await post(c, "/chat/send", doc="dA", chat=cid, text="say hi")
                await chat_idle(c, "dA", cid, 1)
                last = await until(lambda: next((e for e in reversed(t.events) if e["kind"] == "phase"), None))
                assert last["phase"] is None and last["pen"] is None
    run_for(go())


def test_idle_chats_are_not_re_read_for_every_push(chat_env, monkeypatch):
    async def go():
        async with bridge_client() as c:
            async with Tab(c, "dA"):
                idle = [await new_chat(c, "dA") for _ in range(4)]
                for cid in idle:
                    await post(c, "/chat/send", doc="dA", chat=cid, text="say x")
                    await chat_idle(c, "dA", cid, 1)
                for cid in idle:                      # a restart: no live sessions, history on disk only
                    await chat.SESSIONS.pop(("dA", cid)).close()
                busy = await new_chat(c, "dA")
                chat.chats_event("dA")                # the first read of each
                reads = []
                real = chat._read_json
                monkeypatch.setattr(chat, "_read_json", lambda path, default: (reads.append(path), real(path, default))[1])
                await post(c, "/chat/send", doc="dA", chat=busy, text="stream a b c d e f")
                await chat_idle(c, "dA", busy, 1)
                assert [r for r in reads if r.stem in idle] == []
                chat.index("dA").history_file(idle[0]).write_text('{"messages": []}')   # a changed file is read again
                chat.chats_event("dA")
                assert [r.stem for r in reads if r.stem in idle] == [idle[0]]
    run_for(go())


# ─── a chat's pen is its own turn's ──────────────────────────────────────

def test_turn_on_follows_the_turn_and_a_late_exec_is_refused(chat_env):
    async def go():
        async with bridge_client() as c:
            async with Tab(c, "dT1", answer=True):
                try:
                    cid = await new_chat(c, "dT1")
                    agent = f"chat:{cid}"
                    assert chat.doc_of_agent(agent) is None and not chat.turn_on("dT1", cid)
                    await post(c, "/chat/send", doc="dT1", chat=cid, text="hold x")
                    await until(lambda: cur("dT1") and cur("dT1").sent, what="turn held")
                    assert chat.turn_on("dT1", cid) and chat.doc_of_agent(agent) == "dT1"
                    await post(c, "/chat/stop", doc="dT1", chat=cid)
                    assert not chat.turn_on("dT1", cid)        # stopping: nothing more may exec
                    release(chat_env)
                    await until(lambda: not chat.SESSIONS[("dT1", cid)].busy, what="idle")
                    r = await c.post("/exec", json={"code": "1", "timeout": 2, "agent": agent})
                    assert r.status == 409 and "turn is over" in (await r.json())["error"]
                    assert bridge.pen.get("doc:dT1").state()["holder"] is None
                    assert bridge.pen.get("doc:dT1").state()["queue"] == []
                finally:
                    release(chat_env)
    run_for(go())


@pytest.mark.skipif(os.name == "nt", reason="POSIX process groups")
def test_claude_runs_in_its_own_process_group(chat_env):
    async def go():
        async with bridge_client() as c:
            try:
                cid = await new_chat(c, "dT2")
                await post(c, "/chat/send", doc="dT2", chat=cid, text="hold x")
                await until(lambda: cur("dT2") and cur("dT2").sent, what="turn held")
                pid = cur("dT2").proc.pid
                assert os.getpgid(pid) == pid                  # a stop signals the whole tree
            finally:
                release(chat_env)
    run_for(go())


def test_hand_back_frees_a_hold_on_any_file():
    async def go():
        s = chat.Session("dT3", "c0000aaaa")
        other = bridge.pen.get("doc:other")
        assert await other.acquire(s.agent, "x", 0)
        s._hand_back_pen()
        assert other.state()["holder"] is None
    run_for(go())


def test_closing_a_busy_chat_for_delete_adds_no_bridge_down_text(chat_env):
    async def go():
        s = chat.Session("dT4", "c0000bbbb")
        s.busy = True
        await s.close(deleting=True)
        assert s.messages == []
        s2 = chat.Session("dT4", "c0000cccc")
        s2.busy = True
        await s2.close()
        assert [m["text"] for m in s2.messages] == [s2.t("bridge_down")]
    run_for(go())


def test_closing_a_chat_that_holds_the_pen_hands_it_back_and_commits(chat_env):
    async def go():
        async with bridge_client() as c:
            async with Tab(c, "dT5") as t:
                s = chat.session("dT5", chat.current_id("dT5"))
                pen = bridge.pen.get("doc:dT5")
                assert await pen.acquire(s.agent, "x", 0)
                await s.close()
                assert pen.state()["holder"] is None
                await until(lambda: {"type": "commit-undo"} in t.raw, what="commit-undo")
    run_for(go())


def test_a_terminal_holding_the_pen_reaches_the_chats_list_without_sessions(chat_env):
    async def go():
        async with bridge_client() as c:
            async with Tab(c, "dT6") as t:
                pen = bridge.pen.get("doc:dT6")
                assert await pen.acquire("exec:x", "terminal", 0)
                ev = await until(lambda: next((e for e in reversed(t.events) if e["kind"] == "chats"
                                               and (e["pen"]["holder"] or {}).get("label") == "terminal"), None),
                                 what="the chats event")
                assert ev["pen"]["holder"]["id"] == "exec:x"
    run_for(go())


# ─── rows carry a sub line and the open question ─────────────────────────

def _row_with(doc, messages, **entry):
    """The row of a chat that has `messages` on disk and no live session."""
    ix = chat.index(doc)
    e = ix.create("t")
    e.update(entry)
    ix.save()
    ix.history_file(e["id"]).parent.mkdir(parents=True, exist_ok=True)
    ix.history_file(e["id"]).write_text(json.dumps({"messages": messages}))
    return next(r for r in chat.chats_event(doc)["chats"] if r["id"] == e["id"])


def _msg(i, frm, text, **kw):
    return {"id": i, "from": frm, "text": text, "t": 1, **kw}


def test_needs_you_row_has_the_first_question_as_sub_and_ask(chat_env):
    r = _row_with("dR1", [_msg(1, "me", "go"),
                          _msg(2, "claude", "Two things", questions=["Which blue: navy or sky?", "How wide?"])])
    assert r["state"] == "needs_you"
    assert r["sub"] == "Which blue: navy or sky?"
    assert r["ask"] == {"msg": 2, "i": 0, "q": "Which blue: navy or sky?", "opts": ["navy", "sky"]}


def test_ask_matches_what_chat_send_answer_expects(chat_env):
    r = _row_with("dR2", [_msg(7, "claude", "?", questions=["Keep the logo?"])])
    ix = chat.index("dR2")
    s = chat.session("dR2", r["id"])
    target = s.find(r["ask"]["msg"])
    assert target["questions"][r["ask"]["i"]] == r["ask"]["q"]


def test_ask_opts_come_from_the_agents_explicit_options(chat_env):
    q = chat.parse_question("Which blue? | Navy — used a lot | Sky | Both")
    r = _row_with("dR4", [_msg(3, "claude", "?", questions=[q])])
    assert r["sub"] == "Which blue?"
    assert r["ask"] == {"msg": 3, "i": 0, "q": "Which blue?", "opts": ["Navy", "Sky"]}   # two at most, label only
    r = _row_with("dR4", [_msg(3, "claude", "?", questions=["Which blue: navy or sky?"])])
    assert r["ask"]["opts"] == ["navy", "sky"]       # an old plain question is still guessed at


def test_answering_an_option_question_quotes_its_words(chat_env):
    q = chat.parse_question("Which blue? | Navy | Sky")
    r = _row_with("dR5", [_msg(4, "claude", "?", questions=[q])])
    s = chat.session("dR5", r["id"])
    body = {"text": "Navy", "chat": r["id"], "answer": {"msg": 4, "i": 0}}
    async def go():
        code, _ = await chat._send("dR5", body)
        assert code == 200
        mine = [m for m in s.messages if m["from"] == "me"][-1]
        assert mine["answer"] == {"msg": 4, "i": 0}
        assert "Which blue?" in mine["quote"]["text"] and "{" not in mine["quote"]["text"]
        # End the turn this send started: torn down mid-spawn, asyncio on Linux waits forever
        # for the child it was creating (no bridge_client here to shut the sessions down).
        await until(lambda: not s.busy, what="the answer's turn to end")
        await chat.shutdown()
    run(go())


def test_ask_has_no_options_when_the_question_names_none_and_at_most_two(chat_env):
    r = _row_with("dR3", [_msg(1, "claude", "?", questions=["Do you want it big or small and bold?"])])
    assert r["ask"]["opts"] == []
    r = _row_with("dR3", [_msg(1, "claude", "?", questions=["Pick: a / b / c"])])
    assert r["ask"]["opts"] == []                  # three options: none, never a cut list


@pytest.mark.parametrize("q,opts", [
    ("Want a header or footer?", []),              # a sentence: the pieces are not answers
    ("Is it A or B?", []),
    ("Do you want it big or small?", []),
    ("A or B?", ["A", "B"]),                       # the whole question is short
    ("Dark / light?", ["Dark", "light"]),
    ("Which blue: navy or sky?", ["navy", "sky"]),
    ("Which layout? (grid / list)", ["grid", "list"]),
    ("Pick: a / b / c", []),
    ("Keep the logo?", []),
    ("Use --dry-run or --force?", []),
])
def test_opts_only_when_the_question_names_exactly_two(q, opts):
    assert chat._opts_of(q) == opts


def test_sub_keeps_a_leading_flag_or_glob_and_drops_markdown_marks(chat_env):
    assert chat._line("--flag is on") == "--flag is on"
    assert chat._line("*.png files") == "*.png files"
    assert chat._line("## Title") == "Title" and chat._line("> quoted") == "quoted" and chat._line("- item") == "item"
    assert chat._line("\n\n  * a point") == "a point"


def test_a_row_reads_its_history_and_phase_once(chat_env, monkeypatch):
    _row_with("dR8", [_msg(1, "claude", "hi")])
    calls = []
    real = chat._messages_of
    monkeypatch.setattr(chat, "_messages_of", lambda d, c: (calls.append(c), real(d, c))[1])
    chat.chats_event("dR8")
    assert len(calls) == len(chat.index("dR8").chats)


def test_needs_you_from_a_fact_only_has_a_sub_and_no_ask(chat_env):
    r = _row_with("dR4", [_msg(1, "claude", "Done.", remember=["Brand blue is #123456"])])
    assert r["state"] == "needs_you"
    assert r["sub"] == "Brand blue is #123456" and r["ask"] is None


def test_row_plan_flag_follows_the_pending_plan(chat_env):
    plan = {"plan": ["a", "b"]}
    msgs = [_msg(1, "me", "go")]
    assert _row_with("dR6", msgs + [_msg(2, "claude", "Plan", **plan, plan_state="pending")])["plan"] is True
    assert _row_with("dR6", msgs + [_msg(2, "claude", "Plan", **plan, plan_state="approved")])["plan"] is False
    assert _row_with("dR6", msgs + [_msg(2, "claude", "Plan", **plan, plan_state="replaced")])["plan"] is False
    r = _row_with("dR6", msgs + [_msg(2, "claude", "Done.", remember=["Brand blue"])])
    assert r["state"] == "needs_you" and r["plan"] is False        # a fact needs you, not a plan
    assert _row_with("dR6", msgs + [_msg(2, "claude", "ok")])["plan"] is False


def test_sub_of_error_and_done_rows_is_one_short_line(chat_env):
    r = _row_with("dR5", [_msg(1, "me", "go"), _msg(2, "system", "Server is down\nretry later", error=True)])
    assert r["state"] == "error" and r["sub"] == "Server is down" and r["ask"] is None
    long = "# " + "word " * 40 + "\nsecond line"
    r = _row_with("dR5", [_msg(1, "me", "go"), _msg(2, "claude", long)], done_at=9, seen_at=0)
    assert r["state"] == "done_unseen"
    assert len(r["sub"]) <= 60 and r["sub"].endswith("…") and "second" not in r["sub"]
    r = _row_with("dR5", [_msg(1, "me", "go"), _msg(2, "claude", "All set\nmore")])
    assert r["state"] == "idle" and r["sub"] == "All set"


def test_sub_is_none_when_there_is_nothing_to_say(chat_env):
    r = _row_with("dR6", [])
    assert r["sub"] is None and r["ask"] is None


def test_rows_do_not_read_history_files_again_for_the_sub(chat_env, monkeypatch):
    r = _row_with("dR7", [_msg(1, "claude", "hi there")])
    reads = []
    real = chat._read_json
    monkeypatch.setattr(chat, "_read_json", lambda path, default: (reads.append(path), real(path, default))[1])
    chat.chats_event("dR7"); chat.chats_event("dR7")
    assert [p for p in reads if p.stem == r["id"]] == []


# ─── plan blocks, the approve / redo gate, step markers ───────────────────

PLAN = "say Here it is\n```plan\n1. Frame the cards\n2) Set the colors\n- Check contrast\n```"


def test_plan_block_is_taken_out_of_the_reply():
    clean, actions, questions, plan = chat.parse_reply("Ok\n```plan\nA\nB\n```")
    assert (clean, actions, questions, plan) == ("Ok", [], [], ["A", "B"])


def test_plan_steps_lose_their_numbering_and_bullets():
    assert chat.parse_reply("x\n```plan\n1. A\n2) B\n- C\n* D\n```")[3] == ["A", "B", "C", "D"]


def test_plan_is_capped_at_12_steps():
    text = "x\n```plan\n" + "\n".join(f"s{i}" for i in range(20)) + "\n```"
    assert chat.parse_reply(text)[3] == [f"s{i}" for i in range(12)]


async def plan_chat(c, doc, text=PLAN, mode="plan"):
    cid = await new_chat(c, doc)
    await post(c, "/chat/mode", doc=doc, chat=cid, mode=mode)
    await post(c, "/chat/send", doc=doc, chat=cid, text=text)
    return cid, await chat_idle(c, doc, cid, 1)


def claude_msgs(h):
    return [m for m in h["messages"] if m["from"] == "claude"]


def test_a_plan_is_stored_pending_and_chat_cannot_write_yet(chat_env):
    async def go():
        async with bridge_client() as c:
            cid, h = await plan_chat(c, "dP1")
            m = claude_msgs(h)[0]
            assert m["plan"] == ["Frame the cards", "Set the colors", "Check contrast"]
            assert m["plan_state"] == "pending" and "```" not in m["text"]
            assert chat.can_write("chat:" + cid) == (False, "plan")
    run(go())


def test_approve_lets_that_turn_write(chat_env, monkeypatch):
    seen = []
    orig = chat.Session._on_event

    async def spy(self, ev):
        seen.append(chat.can_write(self.agent))
        return await orig(self, ev)
    monkeypatch.setattr(chat.Session, "_on_event", spy)

    async def go():
        async with bridge_client() as c:
            cid, h = await plan_chat(c, "dP2")
            mid = claude_msgs(h)[0]["id"]
            seen.clear()
            status, out = await post(c, "/chat/plan", doc="dP2", chat=cid, msg=mid, action="approve")
            assert status == 200 and out["ok"]
            h = await chat_idle(c, "dP2", cid, 2)
            by_id = {m["id"]: m for m in h["messages"]}
            assert by_id[mid]["plan_state"] == "approved"
            me = [m for m in h["messages"] if m["from"] == "me"][-1]
            assert me["plan_of"] == mid and me["text"] == chat.tr("uk", "plan_go")
            assert seen and all(v == (True, None) for v in seen)       # the approved turn may write
            assert chat.SESSIONS[("dP2", cid)].plan_ok is False        # the flag is only a belt for that turn
            assert chat.can_write("chat:" + cid) == (True, None)       # the chat is in Edit mode now
            assert {r["id"]: r["mode"] for r in await chat_list(c, "dP2")}[cid] == "edit"
            prompt = stdin_msgs(chat_env)[-1]["message"]["content"]
            assert 'Before you start step i, write a line "▸ i/N" on its own.' in str(prompt)
            assert chat.APPROVED in str(prompt) and str(prompt).index(chat.APPROVED) < str(prompt).index("Before you")
            assert chat.APPROVED not in str([m["text"] for m in h["messages"]])
    run(go())


def test_an_approved_plan_keeps_the_chat_writable_for_later_turns(chat_env, monkeypatch):
    seen = []
    orig = chat.Session._on_event

    async def spy(self, ev):
        seen.append(chat.can_write(self.agent))
        return await orig(self, ev)
    monkeypatch.setattr(chat.Session, "_on_event", spy)

    async def go():
        async with bridge_client() as c:
            cid, h = await plan_chat(c, "dP2b")
            mid = claude_msgs(h)[0]["id"]
            await post(c, "/chat/plan", doc="dP2b", chat=cid, msg=mid, action="approve")
            await chat_idle(c, "dP2b", cid, 2)
            seen.clear()
            await post(c, "/chat/send", doc="dP2b", chat=cid, text="say and now the colors")   # a plain follow-up turn
            await chat_idle(c, "dP2b", cid, 3)
            assert seen and all(v == (True, None) for v in seen)
    run(go())


def test_approving_in_ask_mode_switches_to_edit(chat_env):
    async def go():
        async with bridge_client() as c:
            cid, h = await plan_chat(c, "dP2c")
            mid = claude_msgs(h)[0]["id"]
            await post(c, "/chat/mode", doc="dP2c", chat=cid, mode="ask")
            assert (await post(c, "/chat/plan", doc="dP2c", chat=cid, msg=mid, action="approve"))[0] == 200
            await chat_idle(c, "dP2c", cid, 2)
            assert {r["id"]: r["mode"] for r in await chat_list(c, "dP2c")}[cid] == "edit"
            assert chat.can_write("chat:" + cid) == (True, None)
    run(go())


def test_redo_asks_for_another_plan_and_replaces_the_old_one(chat_env):
    async def go():
        async with bridge_client() as c:
            cid, h = await plan_chat(c, "dP3")
            mid = claude_msgs(h)[0]["id"]
            status, _ = await post(c, "/chat/plan", doc="dP3", chat=cid, msg=mid, action="redo")
            assert status == 200
            h = await chat_idle(c, "dP3", cid, 2)
            me = [m for m in h["messages"] if m["from"] == "me"][-1]
            assert me["text"] == chat.tr("uk", "plan_redo")
            assert {m["id"]: m for m in h["messages"]}[mid]["plan_state"] == "replaced"
            assert (await post(c, "/chat/plan", doc="dP3", chat=cid, msg=mid, action="redo"))[0] == 409
    run(go())


def test_feedback_replaces_the_pending_plan(chat_env):
    async def go():
        async with bridge_client() as c:
            cid, h = await plan_chat(c, "dP4")
            mid = claude_msgs(h)[0]["id"]
            await post(c, "/chat/send", doc="dP4", chat=cid, text="say Use blue instead")
            h = await chat_idle(c, "dP4", cid, 2)
            assert {m["id"]: m for m in h["messages"]}[mid]["plan_state"] == "replaced"
    run(go())


def test_an_answer_to_a_question_is_not_feedback(chat_env):
    async def go():
        async with bridge_client() as c:
            text = "say Which?\n```questions\nBlue?\n```\n```plan\nA\n```"
            cid, h = await plan_chat(c, "dP5", text)
            m = claude_msgs(h)[0]
            await post(c, "/chat/send", doc="dP5", chat=cid, text="say yes", answer={"msg": m["id"], "i": 0})
            h = await chat_idle(c, "dP5", cid, 2)
            assert {x["id"]: x for x in h["messages"]}[m["id"]]["plan_state"] == "pending"
    run(go())


def test_old_plan_cannot_be_approved(chat_env):
    async def go():
        async with bridge_client() as c:
            cid, h = await plan_chat(c, "dP6")
            first = claude_msgs(h)[0]["id"]
            await post(c, "/chat/plan", doc="dP6", chat=cid, msg=first, action="redo")
            await chat_idle(c, "dP6", cid, 2)
            await post(c, "/chat/send", doc="dP6", chat=cid, text=PLAN)
            h = await chat_idle(c, "dP6", cid, 3)
            second = claude_msgs(h)[-1]["id"]
            status, out = await post(c, "/chat/plan", doc="dP6", chat=cid, msg=first, action="approve")
            assert (status, out) == (409, {"ok": False, "error": "plan is not pending"})
            before = len(h["messages"])
            assert (await post(c, "/chat/plan", doc="dP6", chat=cid, msg=second, action="approve"))[0] == 200
            await chat_idle(c, "dP6", cid, 4)
            assert len((await history(c, "dP6"))["messages"]) > before
    run(go())


def test_a_new_plan_replaces_the_pending_one(chat_env):
    async def go():
        async with bridge_client() as c:
            cid, h = await plan_chat(c, "dP7")
            first = claude_msgs(h)[0]["id"]
            await post(c, "/chat/mode", doc="dP7", chat=cid, mode="plan")
            await post(c, "/chat/send", doc="dP7", chat=cid, text=PLAN)
            h = await chat_idle(c, "dP7", cid, 2)
            states = [m["plan_state"] for m in claude_msgs(h)]
            assert states == ["replaced", "pending"] and claude_msgs(h)[0]["id"] == first
    run(go())


def test_approval_while_the_chat_is_busy_is_refused(chat_env):
    async def go():
        async with bridge_client() as c:
            cid, h = await plan_chat(c, "dP8")
            mid = claude_msgs(h)[0]["id"]
            await post(c, "/chat/send", doc="dP8", chat=cid, text="hold x")
            s = chat.SESSIONS[("dP8", cid)]
            await until(lambda: s.sent, what="the turn reached claude")
            status, out = await post(c, "/chat/plan", doc="dP8", chat=cid, msg=mid, action="approve")
            assert (status, out["error"]) == (409, "plan is not pending")
            release(chat_env)
            await chat_idle(c, "dP8", cid, 2)
    run(go())


def test_plan_requests_are_validated(chat_env):
    async def go():
        async with bridge_client() as c:
            cid, h = await plan_chat(c, "dP9")
            mid = claude_msgs(h)[0]["id"]
            for body in ({"msg": mid, "action": "nope"}, {"msg": "1", "action": "approve"},
                         {"msg": True, "action": "approve"}, {"msg": mid, "action": "approve", "chat": "cdeadbeef"}):
                body = {"doc": "dP9", "chat": cid, **body}
                assert (await post(c, "/chat/plan", **body))[0] == 400
            assert (await post(c, "/chat/plan", doc="bad doc", chat=cid, msg=mid, action="approve"))[0] == 400
            assert (await post(c, "/chat/plan", doc="dP9", chat=cid, msg=9999, action="approve"))[0] == 409
    run(go())


def test_chat_plan_over_the_socket_pushes_at_once(chat_env):
    async def go():
        async with bridge_client() as c:
            async with Tab(c, "dP10") as t:
                cid, h = await plan_chat(c, "dP10")
                mid = claude_msgs(h)[0]["id"]
                await t.ws.send_str(json.dumps({"type": "chat-plan", "chat": cid, "msg": mid, "action": "approve"}))
                await until(lambda: any(e["kind"] == "chats" and any(r["id"] == cid and r["state"] != "idle"
                                                                    for r in e["chats"]) for e in t.events),
                            what="the list pushed")
                await chat_idle(c, "dP10", cid, 2)
                await t.ws.send_str(json.dumps({"type": "chat-plan", "chat": cid, "msg": mid, "action": "approve"}))
                await until(lambda: any(e["kind"] == "refused" and e["for"] == "chat-plan" for e in t.events),
                            what="a refusal")
    run(go())


def test_plan_block_outside_plan_mode_is_hidden_and_has_no_gate(chat_env):
    async def go():
        async with bridge_client() as c:
            cid, h = await plan_chat(c, "dP11", mode="edit")
            m = claude_msgs(h)[0]
            assert "```" not in m["text"] and "plan" not in m and "plan_state" not in m
            assert m["text"] == "Here it is"
            assert (await post(c, "/chat/plan", doc="dP11", chat=cid, msg=m["id"], action="approve"))[0] == 409
    run(go())


def test_step_marker_becomes_phase_step(chat_env):
    async def go():
        async with bridge_client() as c:
            async with Tab(c, "dP12") as t:
                cid, h = await plan_chat(c, "dP12")
                mid = claude_msgs(h)[0]["id"]
                t.events.clear()
                await post(c, "/chat/plan", doc="dP12", chat=cid, msg=mid, action="approve")
                h = await chat_idle(c, "dP12", cid, 4)       # the plan and three step messages
                steps = [e["step"] for e in t.events if e["kind"] == "phase" and "step" in e]
                assert [2, 3] in steps and [3, 3] in steps
                texts = [m["text"] for m in claude_msgs(h)]
                assert texts[1:] == ["Doing step 1", "Doing step 2", "Doing step 3"]
                streamed = "".join(e["text"] for e in t.events if e["kind"] == "delta")
                assert "▸" not in streamed and "Doing step 2" in streamed
                rec = [m for m in (await history(c, "dP12", turns=True))["messages"] if m["from"] == "turn"][-1]
                assert {"k": "plan", "text": chat.plan_done("uk", 3)} in [
                    {k: v for k, v in s.items() if k != "ms"} for s in rec["steps"]]
                row = next(r for r in chat.chats_event("dP12")["chats"] if r["id"] == cid)
                assert row["step"] is None            # the turn is over
    run(go())


def ctx_row(doc, cid):
    return next(r for r in chat.chats_event(doc)["chats"] if r["id"] == cid)


def test_context_percent_from_usage(chat_env):
    async def go():
        async with bridge_client() as c:
            async with Tab(c, "dX1") as t:
                cid = await new_chat(c, "dX1")
                assert ctx_row("dX1", cid)["ctx"] is None
                await post(c, "/chat/send", doc="dX1", chat=cid, text="CTX: 20000 4000 0 200000 hi")
                h = await chat_idle(c, "dX1", cid, 1)
                assert h["ctx"] == 12
                assert [e["pct"] for e in t.events if e["kind"] == "ctx"] == [12]
                assert ctx_row("dX1", cid)["ctx"] == 12
                # the same value again is no event; a subagent's own context is ignored
                await post(c, "/chat/send", doc="dX1", chat=cid, text="CTXSUB: 190000 again")
                await chat_idle(c, "dX1", cid, 2)
                assert [e["pct"] for e in t.events if e["kind"] == "ctx"] == [12]
                assert ctx_row("dX1", cid)["ctx"] == 12
            return cid
    cid = run(go())
    chat.reset()               # a restart: no session, the entry still has it
    assert ctx_row("dX1", cid)["ctx"] == 12

    async def again():
        async with bridge_client() as c:
            assert (await history(c, "dX1"))["ctx"] == 12
    run(again())


def test_context_window_defaults_to_200k(chat_env):
    async def go():
        async with bridge_client() as c:
            cid = await new_chat(c, "dX2")
            await post(c, "/chat/send", doc="dX2", chat=cid, text="CTX: 40000 0 0 - hi")
            assert (await chat_idle(c, "dX2", cid, 1))["ctx"] == 20
    run(go())


def test_context_window_is_the_largest_one_the_result_reports(chat_env):
    async def go():
        async with bridge_client() as c:
            async with Tab(c, "dX3") as t:
                cid = await new_chat(c, "dX3")
                await post(c, "/chat/send", doc="dX3", chat=cid, text="CTX: 100000 0 0 200000,1000000 hi")
                h = await chat_idle(c, "dX3", cid, 1)
                assert h["ctx"] == 10
                assert [e["pct"] for e in t.events if e["kind"] == "ctx"] == [50, 10]   # 200k until the result
    run(go())


def test_context_percent_stays_within_0_to_100(chat_env):
    async def go():
        async with bridge_client() as c:
            cid = await new_chat(c, "dX4")
            await post(c, "/chat/send", doc="dX4", chat=cid, text="CTX: 900000 0 0 200000 hi")
            assert (await chat_idle(c, "dX4", cid, 1))["ctx"] == 100
    run(go())


def test_a_marker_line_outside_an_approved_turn_is_left_alone(chat_env):
    async def go():
        async with bridge_client() as c:
            for mode in ("plan", "edit"):
                cid, h = await plan_chat(c, "dP13", text="say before\n▸ 2/3\nafter", mode=mode)
                assert claude_msgs(h)[0]["text"] == "before\n▸ 2/3\nafter"
    run(go())


def test_row_step_follows_the_running_turn(chat_env):
    async def go():
        async with bridge_client() as c:
            cid = await new_chat(c, "dP14")
            s = chat.session("dP14", cid)
            row = lambda: next(r for r in chat.chats_event("dP14")["chats"] if r["id"] == cid)
            assert row()["step"] is None
            s.busy, s.step = True, [2, 5]
            assert row()["step"] == [2, 5] and s.phase_now()["step"] == [2, 5]
            s.busy = False
            assert row()["step"] is None
    run(go())


def test_system_prompt_teaches_the_plan_block():
    example = chat.SYSTEM_PROMPT.split("```plan\n", 1)[1].split("```", 1)[0]
    assert "12" in chat.SYSTEM_PROMPT and "Plan mode" in chat.SYSTEM_PROMPT
    assert chat.parse_reply("x\n```plan\n" + example + "```")[3] == example.strip().splitlines()


def test_out_of_range_marker_is_kept_in_the_saved_and_the_streamed_text(chat_env):
    s = chat.Session("dM1", "c00000001")
    s.plan_ok = True
    assert s._hide_steps("a\n▸ 5/3\nb") == ("a\n▸ 5/3\nb", None)
    assert s._stream_text("a\n▸ 5/3\nb\n") == "a\n▸ 5/3\nb\n"
    assert s._hide_steps("a\n▸ 2/3\nb") == ("a\nb", [2, 3])
    assert s._stream_text("a\n▸ 2/3\nb\n") == "a\nb\n"


def test_a_partial_marker_line_does_not_leak_into_the_next_message(chat_env):
    async def go():
        s = chat.Session("dM2", "c00000002")
        s.plan_ok = True
        assert s._stream_text("hi\n▸ ") == "hi\n"
        s.turn_mode = "plan"

        async def nothing(*a, **k):
            pass
        s.push = s.set_stage = nothing
        await s._on_event({"type": "assistant", "message": {"content": []}})
        assert s._stream_text("next\n") == "next\n"
    run(go())


def test_a_stray_plan_block_that_is_the_whole_reply_saves_nothing(chat_env):
    async def go():
        async with bridge_client() as c:
            cid = await new_chat(c, "dP15")
            await post(c, "/chat/send", doc="dP15", chat=cid, text="say ```plan\nA\n```")
            h = await until_idle(c, "dP15", cid)
            assert claude_msgs(h) == []
    run(go())


async def until_idle(c, doc, cid):
    async def ok():
        r = await c.get("/chat", params={"doc": doc, "chat": cid}, headers=PLUGIN)
        h = await r.json()
        return h if not h["busy"] and any(m["from"] == "turn" for m in h["messages"]) else None
    return await until(ok, what="idle after a turn")


@pytest.mark.parametrize("n,uk,en", [(1, "1 крок", "1 step"), (2, "2 кроки", "2 steps"), (5, "5 кроків", "5 steps"),
                                     (11, "11 кроків", "11 steps"), (12, "12 кроків", "12 steps"),
                                     (21, "21 крок", "21 steps"), (22, "22 кроки", "22 steps")])
def test_plan_done_uses_the_right_plural(n, uk, en):
    assert chat.plan_done("uk", n).startswith(uk + " ") and chat.plan_done("en", n).startswith(en + " ")
    assert chat.plan_done("vi", n).startswith(f"{n} bước")


@pytest.mark.parametrize("how", ["error", "stop"])
def test_plan_ok_resets_after_a_stop_or_an_error(chat_env, monkeypatch, how):
    seen = []

    async def turn(self, job, cfg):
        seen.append(self.plan_ok)
        if how == "stop":
            self.stopping = True
            return None
        return "boom"

    async def go():
        async with bridge_client() as c:
            cid, h = await plan_chat(c, "dP16")
            mid = claude_msgs(h)[0]["id"]
            monkeypatch.setattr(chat.Session, "_agent_turn", turn)
            assert (await post(c, "/chat/plan", doc="dP16", chat=cid, msg=mid, action="approve"))[0] == 200
            await until_idle(c, "dP16", cid)
            assert seen == [True] and chat.SESSIONS[("dP16", cid)].plan_ok is False
    run(go())


# ─── a turn's changes, and a read-only chat that writes ───────────────────

def exec_rids(t):
    return [m["id"] for m in t.raw if m.get("type") == "exec"]


async def tab_changes(t, rids, items=None, n=None):
    """The plugin reports changes (items default to three renames under Settings/Row)."""
    items = items if items is not None else [
        {"id": f"1:{i}", "kind": "rename", "from": f"Frame {i}", "to": f"Settings/Row/Item {i}"} for i in range(3)]
    m = {"type": "changes", "rids": rids, "items": items}
    if n is not None:
        m["n"] = n
    await t.ws.send_str(json.dumps(m))
    await asyncio.sleep(0.05)


async def held_turn(c, t, chat_env, monkeypatch, doc, word="EXECHOLD: 1", mode=None):
    """A chat whose turn has run one exec and is held; returns (chat id, the exec's rid)."""
    point_fake_at(c, monkeypatch)
    cid = await new_chat(c, doc)
    if mode:
        await post(c, "/chat/mode", doc=doc, chat=cid, mode=mode)
    await post(c, "/chat/send", doc=doc, chat=cid, text=word)
    await until(lambda: exec_rids(t), what="the chat's exec reached the plugin")
    await until(lambda: states(t).get(cid) in ("holding", "running"), what="held")
    return cid, exec_rids(t)[-1]


async def turn_record(c, doc, cid):
    await chat_idle(c, doc, cid, 1)
    r = await c.get("/chat", params={"doc": doc, "chat": cid}, headers=PLUGIN)
    return [m for m in (await r.json())["messages"] if m["from"] == "turn"][-1]


def test_turn_record_counts_the_changes(chat_env, monkeypatch):
    async def go():
        async with bridge_client() as c:
            async with Tab(c, "docC01", answer=True) as t:
                try:
                    cid, rid = await held_turn(c, t, chat_env, monkeypatch, "docC01")
                    await tab_changes(t, [rid])
                    await tab_changes(t, [])                          # the designer's own edit
                    await tab_changes(t, [rid, "unknown-rid"], items=[
                        {"id": "2:1", "kind": "create", "from": None, "to": "Section/Card"}])
                    release(chat_env)
                    m = await turn_record(c, "docC01", cid)
                    assert m["changes"]["n"] == 4 and len(m["changes"]["items"]) == 4
                    assert m["changes"]["page_only"] is True
                    edit = [s for s in m["steps"] if s["k"] == "edit"]
                    assert len(edit) == 1 and edit[0]["n"] == 4
                    assert edit[0]["text"] == "Settings/Row/* · Section/*"
                    assert m["steps"][-1]["k"] != "edit" or m["end"] == "done"
                finally:
                    release(chat_env)
    run_for(go())


def test_changes_from_the_designer_are_ignored(chat_env, monkeypatch):
    async def go():
        async with bridge_client() as c:
            async with Tab(c, "docC02", answer=True) as t:
                try:
                    cid, rid = await held_turn(c, t, chat_env, monkeypatch, "docC02")
                    await tab_changes(t, [])
                    release(chat_env)
                    m = await turn_record(c, "docC02", cid)
                    assert m["changes"] == {"n": 0, "items": [], "page_only": True}
                    assert not [s for s in m["steps"] if s["k"] == "edit"]
                finally:
                    release(chat_env)
    run_for(go())


def test_count_keeps_going_past_the_items_cap(chat_env, monkeypatch):
    async def go():
        async with bridge_client() as c:
            async with Tab(c, "docC03", answer=True) as t:
                try:
                    cid, rid = await held_turn(c, t, chat_env, monkeypatch, "docC03")
                    many = [{"id": f"3:{i}", "kind": "edit", "from": "A", "to": "A", "props": ["fills"]} for i in range(60)]
                    await tab_changes(t, [rid], items=many)
                    await tab_changes(t, [rid], items=many[:5], n=1000)        # the plugin capped this one itself
                    release(chat_env)
                    m = await turn_record(c, "docC03", cid)
                    assert m["changes"]["n"] == 1060 and len(m["changes"]["items"]) == chat.CHANGE_ITEMS
                    assert [s for s in m["steps"] if s["k"] == "edit"][0]["text"] == chat.tr("uk", "layers_many", n=1060)
                finally:
                    release(chat_env)
    run_for(go())


def test_changes_after_the_turn_are_dropped(chat_env, monkeypatch):
    async def go():
        async with bridge_client() as c:
            async with Tab(c, "docC04", answer=True) as t:
                try:
                    cid, rid = await held_turn(c, t, chat_env, monkeypatch, "docC04")
                    release(chat_env)
                    await turn_record(c, "docC04", cid)
                    await tab_changes(t, [rid])
                    assert cur("docC04").changes is None
                finally:
                    release(chat_env)
    run_for(go())


async def ask_turn(c, t, chat_env, monkeypatch, doc, mode="ask"):
    return await held_turn(c, t, chat_env, monkeypatch, doc, word="PEXECHOLD: 1", mode=mode)


def test_ask_chat_that_writes_is_stopped(chat_env, monkeypatch):
    async def go():
        async with bridge_client() as c:
            async with Tab(c, "docC05", answer=True) as t:
                try:
                    cid, rid = await ask_turn(c, t, chat_env, monkeypatch, "docC05")
                    await tab_changes(t, [rid])
                    await tab_changes(t, [rid])                       # a second burst: no second report
                    await until(lambda: not cur("docC05").busy, what="the turn was stopped")
                    h = await history(c, "docC05", turns=True)
                    sys_ = [m for m in h["messages"] if m["from"] == "system"]
                    assert [(m["kind"], m["n"], m["mode"]) for m in sys_] == [("read_only_wrote", 3, "ask")]
                    assert sys_[0]["text"] == chat.tr("uk", "read_only_wrote", n=3, mode=chat.tr("uk", "mode_ask"))
                    assert h["messages"][-1]["end"] == "stopped"
                    assert bridge.pen.get("doc:docC05").state()["holder"] is None
                    assert any(e["kind"] == "message" and e["message"].get("kind") == "read_only_wrote" for e in t.events)
                finally:
                    release(chat_env)
    run_for(go())


def test_unapproved_plan_chat_that_writes_is_stopped(chat_env, monkeypatch):
    async def go():
        async with bridge_client() as c:
            async with Tab(c, "docC06", answer=True) as t:
                try:
                    cid, rid = await ask_turn(c, t, chat_env, monkeypatch, "docC06", mode="plan")
                    await tab_changes(t, [rid])
                    await until(lambda: not cur("docC06").busy, what="the turn was stopped")
                    sys_ = [m for m in (await history(c, "docC06"))["messages"] if m["from"] == "system"]
                    assert [(m["kind"], m["mode"]) for m in sys_] == [("read_only_wrote", "plan")]
                finally:
                    release(chat_env)
    run_for(go())


def test_no_violation_without_an_ask_exec(chat_env, monkeypatch):
    async def go():
        async with bridge_client() as c:
            async with Tab(c, "docC07", answer=True) as t:
                try:
                    cid, rid = await ask_turn(c, t, chat_env, monkeypatch, "docC07")
                    await tab_changes(t, [])                          # the designer edits while an Ask chat reads
                    await tab_changes(t, ["no-such-exec"])
                    assert cur("docC07").busy
                    release(chat_env)
                    h = await history(c, "docC07")
                    await chat_idle(c, "docC07", cid, 1)
                    assert not [m for m in (await history(c, "docC07"))["messages"] if m["from"] == "system"]
                finally:
                    release(chat_env)
    run_for(go())


def test_edit_chat_reading_in_parallel_is_not_a_violation(chat_env, monkeypatch):
    async def go():
        async with bridge_client() as c:
            async with Tab(c, "docC08", answer=True) as t:
                try:
                    cid, rid = await ask_turn(c, t, chat_env, monkeypatch, "docC08", mode="edit")
                    await tab_changes(t, [rid])
                    assert cur("docC08").busy
                    release(chat_env)
                    await chat_idle(c, "docC08", cid, 1)
                    assert not [m for m in (await history(c, "docC08"))["messages"] if m["from"] == "system"]
                finally:
                    release(chat_env)
    run_for(go())


def test_a_write_exec_in_the_burst_means_no_violation(chat_env, monkeypatch):
    async def go():
        async with bridge_client() as c:
            async with Tab(c, "docC09", answer=True) as t:
                try:
                    cid, rid = await ask_turn(c, t, chat_env, monkeypatch, "docC09")
                    # another chat's write exec (a terminal's) is in the burst: the change may be its own
                    await tab_changes(t, [rid, "w"])
                    bridge.RECENT["w"] = {"agent": None, "parallel": False, "conn": next(iter(bridge.PLUGINS)), "t0": 0, "end": 1e18}
                    await tab_changes(t, [rid, "w"])
                    assert cur("docC09").busy
                finally:
                    release(chat_env)
    run_for(go())


def test_a_recent_write_on_the_same_file_means_no_violation(chat_env, monkeypatch):
    async def go():
        async with bridge_client() as c:
            async with Tab(c, "docC10", answer=True) as t:
                try:
                    cid, rid = await ask_turn(c, t, chat_env, monkeypatch, "docC10")
                    # another chat's write exec on this file ended a moment ago; its change batch names only our read
                    bridge.RECENT["w2"] = {"agent": "chat:other", "parallel": False, "conn": next(iter(bridge.PLUGINS)),
                                           "t0": time.time(), "end": time.monotonic()}
                    await tab_changes(t, [rid])
                    assert cur("docC10").busy and not cur("docC10").violated
                    del bridge.RECENT["w2"]
                    bridge.RECENT["r2"] = {"agent": "chat:other", "parallel": True, "conn": next(iter(bridge.PLUGINS)),
                                           "t0": time.time(), "end": time.monotonic()}
                    await tab_changes(t, [rid])                       # a read does not own a change
                    await until(lambda: not cur("docC10").busy, what="the turn was stopped")
                finally:
                    release(chat_env)
    run_for(go())


def test_a_violation_stop_keeps_the_queued_messages(chat_env, monkeypatch):
    async def go():
        async with bridge_client() as c:
            async with Tab(c, "docC11", answer=True) as t:
                try:
                    cid, rid = await ask_turn(c, t, chat_env, monkeypatch, "docC11")
                    await post(c, "/chat/send", doc="docC11", chat=cid, text="say later")
                    await tab_changes(t, [rid])
                    h = await chat_idle(c, "docC11", cid, 1)
                    assert [m["text"] for m in claude_msgs(h)] == ["later"]      # the queued message ran as the next turn
                    assert [m["kind"] for m in h["messages"] if m["from"] == "system"] == ["read_only_wrote"]
                    assert not cur("docC11").stopping
                finally:
                    release(chat_env)
    run_for(go())


def test_a_violation_is_recorded_in_the_turn(chat_env, monkeypatch):
    async def go():
        async with bridge_client() as c:
            async with Tab(c, "docC12", answer=True) as t:
                try:
                    cid, rid = await ask_turn(c, t, chat_env, monkeypatch, "docC12")
                    await tab_changes(t, [rid])
                    h = await until_idle(c, "docC12", cid)
                    m = [x for x in h["messages"] if x["from"] == "turn"][-1]
                    said = [x for x in h["messages"] if x.get("kind") == "read_only_wrote"][0]
                    assert m["end"] == "stopped" and said["n"] == 3
                    assert m["changes"]["n"] == said["n"] and len(m["changes"]["items"]) == 3
                    assert m["changes"]["page_only"] is True
                    assert [s["n"] for s in m["steps"] if s["k"] == "edit"] == [3]
                finally:
                    release(chat_env)
    run_for(go())


def test_recent_stays_bounded_without_change_reports(chat_env, monkeypatch):
    monkeypatch.setattr(bridge, "RECENT_KEEP", 0.0)
    bridge.RECENT.clear()

    async def go():
        async with bridge_client() as c:
            async with Tab(c, "docC13", answer=True):
                for _ in range(12):
                    r = await c.post("/exec", json={"code": "return 1", "target": "docC13"})
                    assert r.status == 200
                    await asyncio.sleep(0.002)
                assert len(bridge.RECENT) <= 1
    run_for(go())


@pytest.mark.parametrize("n", [1, 2, 5, 11, 21, 22])
def test_layer_counts_follow_each_languages_plural_rules(n):
    one_en = n == 1
    assert chat._layers("en", n) == f"{n} layer" + ("" if one_en else "s")
    assert chat._layers("uk", n) == chat.tr("uk", "layers_one" if n in (1, 21) else "layers_few" if n in (2, 22)
                                            else "layers_many", n=n)
    assert chat._layers("vi", n) == f"{n} layer"
    en = chat.read_only_text("en", n, "Ask")
    assert chat._layers("en", n) in en and (one_en or f"{n} layer." not in en) and (not one_en or "1 layers" not in en)
    assert str(n) in chat.read_only_text("uk", n, "Ask") and str(n) in chat.read_only_text("vi", n, "Ask")


def test_edit_summary_names_at_most_two_prefixes():
    items = lambda *names: [{"kind": "rename", "from": "x", "to": n} for n in names]
    s = lambda it, n=None: chat.edit_summary("uk", it, n if n is not None else len(it))
    assert s(items("A/B/1", "A/B/2", "C/3")) == "A/B/* · C/*"
    assert s(items("A/1", "B/2", "C/3")) == chat.tr("uk", "layers_few", n=3)
    assert s(items("A/1", "plain")) == chat.tr("uk", "layers_few", n=2)
    assert s([{"kind": "delete", "from": "Old/Row", "to": None}]) == "Old/*"
    assert s(items("A/1"), 60) == chat.tr("uk", "layers_many", n=60)        # items were capped: no claim about prefixes
    