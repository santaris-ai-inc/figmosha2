"""The per-document queue: several agents, several Figma files, no conflicts.

    pytest tests/test_queue.py
"""
import asyncio
import json

import bridge
import chat
import chats as chats_mod
import pytest
from aiohttp.test_utils import TestClient, TestServer
from test_bridge import FakePlugin, make_client, run


async def hello(plugin, name, sig):
    await plugin.ws.send_str(json.dumps({"type": "hello", "name": name, "docSig": sig}))
    await asyncio.sleep(0.05)


class GatedPlugin(FakePlugin):
    """Holds every exec until the test lets it go (release), without blocking its socket.
    A script "runs" as long as the test wants, so nothing here waits on the clock."""

    def __init__(self, client):
        super().__init__(client)
        self.held = []         # (id, code) of the execs that have no answer yet

    async def _pump(self):
        async for msg in self.ws:
            m = json.loads(msg.data)
            self.received.append(m)
            if m.get("type") == "exec":
                self.seen_codes.append(m["code"])
                self.held.append((m["id"], m["code"]))

    async def release(self):
        rid, code = self.held.pop(0)
        await self.ws.send_str(json.dumps({"type": "result", "id": rid, "text": code}))


async def until(cond, timeout=5.0, what="condition"):
    end = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < end:
        if cond():
            return
        await asyncio.sleep(0.01)
    raise AssertionError(f"timed out waiting for {what}")


async def settle():
    """Give the bridge a moment to send what it would send (it must not)."""
    await asyncio.sleep(0.05)


def post(c, **body):
    body.setdefault("timeout", 5)
    return c.post("/exec", json=body)


def test_writers_on_one_file_run_one_after_another():
    async def go():
        c = await make_client()
        async with GatedPlugin(c) as p:
            await hello(p, "A", "doc-a")
            jobs = [asyncio.create_task(post(c, code=f"w{i}", agent=f"agent{i}")) for i in range(3)]
            for n in (1, 2, 3):
                await until(lambda: len(p.seen_codes) == n, what=f"exec {n}")
                await settle()
                assert len(p.seen_codes) == n, "writes overlapped instead of queueing"
                await p.release()
            rs = await asyncio.gather(*jobs)
            assert [r.status for r in rs] == [200, 200, 200]
            waited = sorted([(await r.json())["queued_ms"] for r in rs])
            assert waited[0] < 100 and waited[-1] > waited[0]
        await c.close()
    run(go())


def test_different_files_do_not_wait_for_each_other():
    async def go():
        c = await make_client()
        async with GatedPlugin(c) as a, GatedPlugin(c) as b:
            await hello(a, "A", "doc-a")
            await hello(b, "B", "doc-b")
            jobs = [asyncio.create_task(post(c, code="x", target="A")),
                    asyncio.create_task(post(c, code="y", target="B"))]
            # Both scripts are sent while neither has an answer yet.
            await until(lambda: a.seen_codes == ["x"] and b.seen_codes == ["y"], what="both sent")
            await a.release()
            await b.release()
            rs = await asyncio.gather(*jobs)
            assert [r.status for r in rs] == [200, 200]
        await c.close()
    run(go())


def test_busy_file_gives_up_without_running():
    """A caller that won't wait longer than queue_timeout gets 503 'file busy',
    and its script is never sent — so retrying it is safe."""
    async def go():
        c = await make_client()
        async with GatedPlugin(c) as p:
            await hello(p, "A", "doc-a")
            first = asyncio.create_task(post(c, code="long", agent="designer"))
            await until(lambda: p.seen_codes == ["long"], what="the first script runs")
            r = await post(c, code="impatient", agent="copywriter", queue_timeout=0.05)
            body = await r.json()
            assert r.status == 503 and "busy" in body["error"]
            assert body["pen"]["holder"]["label"] == "designer"
            await p.release()
            assert (await first).status == 200
            assert p.seen_codes == ["long"], "the impatient script must not run"
        await c.close()
    run(go())


def test_two_tabs_on_one_document_share_one_queue():
    """Same document in two tabs = two connections, one document: writes routed
    to either tab must still queue behind each other."""
    async def go():
        c = await make_client()
        async with GatedPlugin(c) as tab1, GatedPlugin(c) as tab2:
            await hello(tab1, "A", "doc-a")
            await hello(tab2, "A", "doc-a")
            conns = [f["conn"] for f in (await (await c.get("/targets")).json())["files"]]
            jobs = [asyncio.create_task(post(c, code="1", target=conns[0])),
                    asyncio.create_task(post(c, code="2", target=conns[1]))]
            seen = lambda: len(tab1.seen_codes) + len(tab2.seen_codes)  # noqa: E731
            for n in (1, 2):
                await until(lambda: seen() == n, what=f"exec {n}")
                await settle()
                assert seen() == n, "the two tabs ran scripts at once"
                await (tab1 if tab1.held else tab2).release()
            rs = await asyncio.gather(*jobs)
            assert [r.status for r in rs] == [200, 200]
        await c.close()
    run(go())


def test_same_named_files_are_reachable_by_conn_id():
    """Two different files both called 'Untitled': the name is ambiguous (409
    that suggests an id), and either the document id or the conn id picks one."""
    async def go():
        c = await make_client()
        async with FakePlugin(c) as a, FakePlugin(c) as b:
            await hello(a, "Untitled", "dk2m9first")
            await hello(b, "Untitled", "dk2m9second")
            r = await post(c, code="x", target="Untitled")
            assert r.status == 409 and "-T " in (await r.json())["error"]

            conns = {f["conn"] for f in (await (await c.get("/targets")).json())["files"]}
            for conn in conns:
                r = await post(c, code=f"to {conn}", target=conn)
                assert r.status == 200
            assert len(a.seen_codes) == 1 and len(b.seen_codes) == 1

            # The document id survives reconnects, so it is the one to keep.
            r = await post(c, code="by doc", target="dk2m9s")
            assert r.status == 200 and b.seen_codes[-1] == "by doc"
        await c.close()
    run(go())


def test_status_shows_who_is_running_and_waiting():
    async def go():
        c = await make_client()
        async with GatedPlugin(c) as p:
            await hello(p, "A", "doc-a")
            jobs = [asyncio.create_task(post(c, code="1", agent="designer"))]
            await until(lambda: p.seen_codes == ["1"], what="the designer takes the file")
            jobs.append(asyncio.create_task(post(c, code="2", agent="copywriter")))

            async def queue():
                return (await (await c.get("/status")).json())["files"][0]["queue"]
            for _ in range(100):
                q = await queue()
                if q["waiting"]:
                    break
                await asyncio.sleep(0.01)
            assert q["running"]["agent"] == "designer"
            assert q["waiting"] == ["copywriter"]
            await p.release()
            await until(lambda: len(p.seen_codes) == 2, what="the copywriter runs")
            await p.release()
            await asyncio.gather(*jobs)
            assert await queue() == {"running": None, "waiting": []}
        await c.close()
    run(go())


# ─── the pen ─────────────────────────────────────────────────────────
CHAT1 = "chat:c1aaaaaaa"
CHAT2 = "chat:c2bbbbbbb"


def pen_of(sig):
    return bridge.pen.get(f"doc:{sig}")


LIVE = {}      # chat agent -> [its document, whether its turn is on]


def live_chat(agent, doc="doc-a", on=True):
    LIVE[agent] = [doc, on]


@pytest.fixture(autouse=True)
def chats(monkeypatch):
    """Chat agents that belong to a file, with a turn the test switches on and off."""
    LIVE.clear()
    live_chat(CHAT1)
    live_chat(CHAT2)
    monkeypatch.setattr(chat, "doc_of_agent", lambda a: (LIVE.get(a) or [None])[0])
    monkeypatch.setattr(chat, "turn_on", lambda d, c: (LIVE.get("chat:" + c) or [None, False])[1])
    yield
    LIVE.clear()


def test_chat_keeps_the_pen_between_its_execs():
    async def go():
        c = await make_client()
        async with GatedPlugin(c) as p:
            await hello(p, "A", "doc-a")
            job = asyncio.create_task(post(c, code="mine", agent=CHAT1))
            await until(lambda: len(p.seen_codes) == 1, what="chat exec")
            await p.release()
            assert (await job).status == 200
            r = await post(c, code="terminal", agent="terminal-x", queue_timeout=0.2)
            body = await r.json()
            assert r.status == 503
            assert body["pen"]["holder"]["id"] == CHAT1
            await settle()
            assert p.seen_codes == ["mine"]
        await c.close()
    run(go())


def test_terminal_exec_takes_and_returns_the_pen():
    async def go():
        c = await make_client()
        async with GatedPlugin(c) as p:
            await hello(p, "A", "doc-a")
            for i in range(2):
                job = asyncio.create_task(post(c, code=f"t{i}", agent="terminal-x"))
                await until(lambda: len(p.held) == 1, what="exec")
                assert pen_of("doc-a").state()["holder"] is not None
                await p.release()
                assert (await job).status == 200
                assert pen_of("doc-a").state()["holder"] is None
        await c.close()
    run(go())


def test_parallel_reads_never_wait_for_the_pen():
    async def go():
        c = await make_client()
        async with GatedPlugin(c) as p:
            await hello(p, "A", "doc-a")
            assert await pen_of("doc-a").acquire(CHAT1, CHAT1, 0)
            job = asyncio.create_task(post(c, code="read", agent="other", parallel=True))
            await until(lambda: len(p.held) == 1, what="parallel exec")
            await p.release()
            assert (await job).status == 200
        await c.close()
    run(go())


def test_chat_that_waited_is_told_to_reread_first():
    async def go():
        c = await make_client()
        async with GatedPlugin(c) as p:
            await hello(p, "A", "doc-a")
            pen = pen_of("doc-a")
            assert await pen.acquire(CHAT1, CHAT1, 0)
            job = asyncio.create_task(post(c, code="W", agent=CHAT2))
            await until(lambda: pen.state()["queue"], what="chat 2 queued")
            pen.release(CHAT1)
            r = await job
            body = await r.json()
            assert r.status == 409
            assert body["pen"] == "granted" and "re-read" in body["error"]
            await settle()
            assert p.seen_codes == []
            assert pen.state()["holder"]["id"] == CHAT2
            job = asyncio.create_task(post(c, code="W", agent=CHAT2))
            await until(lambda: len(p.held) == 1, what="chat 2 retry")
            await p.release()
            assert (await job).status == 200
        await c.close()
    run(go())


def test_chat_pen_wait_is_capped_per_try():
    async def go():
        c = await make_client()
        async with GatedPlugin(c) as p:
            await hello(p, "A", "doc-a")
            assert await pen_of("doc-a").acquire(CHAT1, CHAT1, 0)
            t0 = asyncio.get_running_loop().time()
            old, bridge.pen.PEN_TRY = bridge.pen.PEN_TRY, 0.05
            try:
                r = await post(c, code="W", agent=CHAT2, queue_timeout=5)
            finally:
                bridge.pen.PEN_TRY = old
            body = await r.json()
            assert r.status == 503
            assert asyncio.get_running_loop().time() - t0 < 1
            assert [e["id"] for e in body["pen"]["queue"]] == [CHAT2]
        await c.close()
    run(go())


def test_terminal_that_hangs_up_while_waiting_leaves_the_queue():
    """Server side must notice the hang-up itself: production runs without
    handler cancellation, so the handler is never cancelled."""
    async def go():
        c = TestClient(TestServer(bridge.build_app(), handler_cancellation=False))
        await c.start_server()
        old, bridge.PEN_SLICE = bridge.PEN_SLICE, 0.02
        try:
            async with GatedPlugin(c) as p:
                await hello(p, "A", "doc-a")
                pen = pen_of("doc-a")
                assert await pen.acquire(CHAT1, CHAT1, 0)
                job = asyncio.create_task(post(c, code="T", agent="terminal-x"))
                await until(lambda: any(e["id"].startswith("exec:") for e in pen.state()["queue"]),
                            what="terminal queued")
                job.cancel()
                await until(lambda: not any(e["id"].startswith("exec:") for e in pen.state()["queue"]),
                            what="terminal gone")
                assert pen.state()["holder"]["id"] == CHAT1
                pen.release(CHAT1)
                await settle()
                assert pen.state()["holder"] is None
                assert p.seen_codes == []
        finally:
            bridge.PEN_SLICE = old
            await c.close()
    run(go())


def test_real_file_busy_when_the_lock_is_held_without_the_pen():
    async def go():
        c = await make_client()
        async with GatedPlugin(c) as p:
            await hello(p, "A", "doc-a")
            lock = bridge._lock_for("doc:doc-a")
            await lock.acquire()
            try:
                r = await post(c, code="x", agent="terminal-x", queue_timeout=0.05)
                body = await r.json()
                assert r.status == 503 and "file busy" in body["error"]
                assert p.seen_codes == []
                assert pen_of("doc-a").state()["holder"] is None
            finally:
                lock.release()
        await c.close()
    run(go())


def test_write_is_logged_on_the_pen():
    async def go():
        c = await make_client()
        async with GatedPlugin(c) as p:
            await hello(p, "A", "doc-a")
            job = asyncio.create_task(post(c, code="w", agent=CHAT1))
            await until(lambda: len(p.held) == 1, what="chat exec")
            await p.release()
            await job
            writes = pen_of("doc-a").state()["writes"]
            assert writes[-1]["id"] == CHAT1
            job = asyncio.create_task(post(c, code="r", agent="other", parallel=True))
            await until(lambda: len(p.held) == 1, what="parallel exec")
            await p.release()
            await job
            assert pen_of("doc-a").state()["writes"] == writes
        await c.close()
    run(go())


def test_caller_granted_then_found_gone_leaves_no_trace():
    async def go():
        c = TestClient(TestServer(bridge.build_app(), handler_cancellation=False))
        await c.start_server()
        try:
            async with GatedPlugin(c) as p:
                await hello(p, "A", "doc-a")
                key = "doc:doc-a"
                pen = pen_of("doc-a")
                orig = bridge._gone
                bridge._gone = lambda request: True   # the caller is already gone
                try:
                    r = await post(c, code="T", agent="terminal-x")
                finally:
                    bridge._gone = orig
                assert r.status == 499
                assert bridge.QUEUE[key]["waiting"] == []
                assert pen.state()["holder"] is None
                assert p.seen_codes == []
        finally:
            await c.close()
    run(go())


def test_status_shows_the_pen_holder_and_queue():
    async def go():
        c = await make_client()
        async with GatedPlugin(c) as p:
            await hello(p, "A", "doc-a")
            pen = pen_of("doc-a")
            assert await pen.acquire(CHAT1, CHAT1, 0)
            waiter = asyncio.create_task(pen.acquire(CHAT2, CHAT2, 5))
            await until(lambda: pen.state()["queue"], what="chat 2 queued")
            files = (await (await c.get("/status")).json())["files"]
            st = files[0]["pen"]
            assert st["holder"]["label"] == CHAT1
            assert [e["label"] for e in st["queue"]] == [CHAT2]
            assert "writes" not in st
            pen.release(CHAT1)
            await waiter
            pen.release(CHAT2)
        await c.close()
    run(go())


# ─── a chat's pen is its own file's, and its turn's ──────────────────
def test_chat_exec_on_another_file_is_one_shot():
    async def go():
        c = await make_client()
        async with GatedPlugin(c) as a, GatedPlugin(c) as b:
            await hello(a, "A", "doc-a")
            await hello(b, "B", "doc-b")
            job = asyncio.create_task(post(c, code="other", agent=CHAT1, target="B"))
            await until(lambda: len(b.held) == 1, what="exec on B")
            await b.release()
            assert (await job).status == 200
            assert pen_of("doc-b").state()["holder"] is None
            job = asyncio.create_task(post(c, code="own", agent=CHAT1, target="A"))
            await until(lambda: len(a.held) == 1, what="exec on A")
            await a.release()
            assert (await job).status == 200
            assert pen_of("doc-a").state()["holder"]["id"] == CHAT1   # kept for the turn
        await c.close()
    run(go())


def test_chat_exec_without_a_running_turn_is_refused():
    async def go():
        c = await make_client()
        async with GatedPlugin(c) as p:
            await hello(p, "A", "doc-a")
            live_chat(CHAT1, on=False)
            r = await post(c, code="late", agent=CHAT1)
            body = await r.json()
            assert r.status == 409 and "turn is over" in body["error"]
            await settle()
            assert p.seen_codes == [] and pen_of("doc-a").state()["holder"] is None
            assert pen_of("doc-a").state()["queue"] == []
        await c.close()
    run(go())


def test_chat_waiting_for_the_pen_when_its_turn_ends_never_holds_it():
    async def go():
        c = await make_client()
        old, bridge.PEN_SLICE = bridge.PEN_SLICE, 0.02
        try:
            async with GatedPlugin(c) as p:
                await hello(p, "A", "doc-a")
                pen = pen_of("doc-a")
                assert await pen.acquire(CHAT2, CHAT2, 0)
                job = asyncio.create_task(post(c, code="W", agent=CHAT1, queue_timeout=5))
                await until(lambda: [e["id"] for e in pen.state()["queue"]] == [CHAT1], what="queued")
                live_chat(CHAT1, on=False)                  # stopped while it waited
                r = await asyncio.wait_for(job, 3)
                assert r.status == 409 and "turn is over" in (await r.json())["error"]
                assert pen.state()["queue"] == [] and pen.state()["holder"]["id"] == CHAT2
                pen.release(CHAT2)
                assert pen.state()["holder"] is None        # nobody was behind it
                assert p.seen_codes == []
        finally:
            bridge.PEN_SLICE = old
            await c.close()
    run(go())


def test_exec_of_a_deleted_chat_does_not_keep_the_pen():
    async def go():
        c = await make_client()
        async with GatedPlugin(c) as p:
            await hello(p, "A", "doc-a")
            LIVE.pop(CHAT1)                                  # its session is gone
            job = asyncio.create_task(post(c, code="x", agent=CHAT1))
            await until(lambda: len(p.held) == 1, what="exec")
            await p.release()
            assert (await job).status == 200
            assert pen_of("doc-a").state()["holder"] is None
        await c.close()
    run(go())


def test_clear_frees_a_pen_held_by_a_chat_with_no_turn():
    async def go():
        c = await make_client()
        async with GatedPlugin(c) as p:
            await hello(p, "A", "doc-a")
            pen = pen_of("doc-a")
            assert await pen.acquire(CHAT1, CHAT1, 0)
            r = await c.post("/clear", json={"target": "A"})
            assert "pen_freed" not in (await r.json())    # its turn is on: left alone
            assert pen.state()["holder"]["id"] == CHAT1
            live_chat(CHAT1, on=False)
            r = await c.post("/clear", json={"target": "A"})
            assert (await r.json())["pen_freed"]
            assert pen.state()["holder"] is None
        await c.close()
    run(go())


def test_concurrent_execs_of_one_named_terminal_hold_the_pen_one_at_a_time():
    async def go():
        c = await make_client()
        async with GatedPlugin(c) as p:
            await hello(p, "A", "doc-a")
            pen = pen_of("doc-a")
            x = asyncio.create_task(post(c, code="X", agent="designer"))
            await until(lambda: len(p.held) == 1, what="X running")
            y = asyncio.create_task(post(c, code="Y", agent="designer"))
            await until(lambda: len(pen.state()["queue"]) == 1, what="Y waits for the pen")
            assert pen.state()["holder"] is not None
            await settle()
            assert p.seen_codes == ["X"]
            await p.release()
            assert (await x).status == 200
            await until(lambda: len(p.held) == 1, what="Y running")
            assert p.seen_codes == ["X", "Y"]
            await p.release()
            assert (await y).status == 200
            assert pen.state()["holder"] is None
        await c.close()
    run(go())


def test_no_commit_undo_while_a_chat_holds_the_pen_after_terminals_finish():
    async def go():
        c = await make_client()
        async with GatedPlugin(c) as p:
            await hello(p, "A", "doc-a")
            pen = pen_of("doc-a")
            x = asyncio.create_task(post(c, code="X", agent="designer"))
            await until(lambda: len(p.held) == 1, what="X running")
            y = asyncio.create_task(post(c, code="Y", agent="designer"))
            chat_job = asyncio.create_task(post(c, code="C", agent=CHAT1, queue_timeout=5))
            await until(lambda: len(pen.state()["queue"]) == 2, what="Y and the chat wait")
            await p.release()
            await x
            await until(lambda: len(p.held) == 1, what="Y running")
            assert pen.state()["holder"]["id"].startswith("exec:")
            await p.release()
            await y
            r = await chat_job            # the chat got the pen after Y: told to re-read
            assert r.status == 409 and (await r.json())["pen"] == "granted"
            n = sum(1 for m in p.received if m.get("type") == "commit-undo")
            assert pen.state()["holder"]["id"] == CHAT1
            await settle()
            assert sum(1 for m in p.received if m.get("type") == "commit-undo") == n
            pen.release(CHAT1)
        await c.close()
    run(go())


def test_one_of_two_execs_of_a_chat_leaving_keeps_the_other_in_line():
    async def go():
        c = TestClient(TestServer(bridge.build_app(), handler_cancellation=False))
        await c.start_server()
        old, bridge.PEN_SLICE = bridge.PEN_SLICE, 0.02
        try:
            async with GatedPlugin(c) as p:
                await hello(p, "A", "doc-a")
                pen = pen_of("doc-a")
                assert await pen.acquire(CHAT2, CHAT2, 0)
                orig = bridge._gone
                first = asyncio.create_task(post(c, code="1", agent=CHAT1, queue_timeout=5))
                second = asyncio.create_task(post(c, code="2", agent=CHAT1, queue_timeout=5))
                await until(lambda: list(bridge.ACTIVE.values()) == [2], what="both in line")
                target = []

                def fake_gone(request):
                    if not target:
                        target.append(request)     # the first one the bridge looks at hangs up
                    return request is target[0]
                bridge._gone = fake_gone
                try:
                    await until(lambda: list(bridge.ACTIVE.values()) == [1], what="one left")
                    await settle()
                    assert [e["id"] for e in pen.state()["queue"]] == [CHAT1]   # the other keeps its place
                finally:
                    bridge._gone = orig
                    pen.release(CHAT2)
                    for j in (first, second):
                        j.cancel()
        finally:
            bridge.PEN_SLICE = old
            await c.close()
    run(go())


def test_terminal_that_wrote_tells_the_tabs_to_commit_undo():
    async def go():
        c = await make_client()
        async with GatedPlugin(c) as p:
            await hello(p, "A", "doc-a")
            job = asyncio.create_task(post(c, code="w", agent="terminal-x"))
            await until(lambda: len(p.held) == 1, what="exec")
            await p.release()
            assert (await job).status == 200
            await until(lambda: any(m.get("type") == "commit-undo" for m in p.received), what="commit-undo")
            n = sum(1 for m in p.received if m.get("type") == "commit-undo")
            r = await post(c, code="r", agent="reader", parallel=True)    # a read writes nothing
            await asyncio.sleep(0)
            assert sum(1 for m in p.received if m.get("type") == "commit-undo") == n
        await c.close()
    run(go())


# ─── modes: Ask and unapproved Plan only read ────────────────────────
class _Mode:
    """Stands in for a chat session: only the fields can_write reads."""
    def __init__(self, mode, plan_ok=False):
        self.turn_mode, self.plan_ok = mode, plan_ok

    async def close(self):
        pass


@pytest.fixture
def modes(monkeypatch):
    monkeypatch.setattr(chat, "SESSIONS", {})
    monkeypatch.setattr(chat, "on_pen", lambda key, state: None)    # no real sessions to tell

    def put(agent, mode, doc="doc-a", plan_ok=False):
        chat.SESSIONS[(doc, agent.split(":", 1)[1])] = _Mode(mode, plan_ok)
    return put


def test_ask_chat_cannot_write(modes):
    async def go():
        c = await make_client()
        async with GatedPlugin(c) as p:
            await hello(p, "A", "doc-a")
            modes(CHAT1, "ask")
            r = await post(c, code="write", agent=CHAT1)
            body = await r.json()
            assert r.status == 403 and body["ok"] is False and body["read_only"] == "ask"
            assert body["error"] == ("This chat is in Ask mode: it can only read. Use --parallel to "
                                     "read; ask the designer to switch to Edit to change the file.")
            await settle()
            assert p.seen_codes == [] and pen_of("doc-a").state()["holder"] is None
            assert pen_of("doc-a").state()["queue"] == [] and not bridge.ACTIVE
        await c.close()
    run(go())


def test_ask_chat_can_read_in_parallel(modes):
    async def go():
        c = await make_client()
        async with GatedPlugin(c) as p:
            await hello(p, "A", "doc-a")
            modes(CHAT1, "ask")
            job = asyncio.create_task(post(c, code="read", agent=CHAT1, parallel=True))
            await until(lambda: len(p.held) == 1, what="read")
            await p.release()
            assert (await job).status == 200
        await c.close()
    run(go())


def test_plan_chat_cannot_write_before_approval(modes):
    async def go():
        c = await make_client()
        async with GatedPlugin(c) as p:
            await hello(p, "A", "doc-a")
            modes(CHAT1, "plan")
            r = await post(c, code="write", agent=CHAT1)
            body = await r.json()
            assert r.status == 403 and body["read_only"] == "plan" and "Plan mode" in body["error"]
            await settle()
            assert p.seen_codes == [] and pen_of("doc-a").state()["holder"] is None
            modes(CHAT1, "plan", plan_ok=True)              # approved: writes go through
            job = asyncio.create_task(post(c, code="write", agent=CHAT1))
            await until(lambda: len(p.held) == 1, what="approved write")
            await p.release()
            assert (await job).status == 200
        await c.close()
    run(go())


def test_terminal_is_not_affected_by_chat_modes(modes):
    async def go():
        c = await make_client()
        async with GatedPlugin(c) as p:
            await hello(p, "A", "doc-a")
            modes(CHAT1, "ask")
            job = asyncio.create_task(post(c, code="t", agent="designer"))
            await until(lambda: len(p.held) == 1, what="terminal exec")
            await p.release()
            assert (await job).status == 200
        await c.close()
    run(go())


def test_ask_chat_cannot_write_another_file_either(modes):
    async def go():
        c = await make_client()
        async with GatedPlugin(c) as a, GatedPlugin(c) as b:
            await hello(a, "A", "doc-a")
            await hello(b, "B", "doc-b")
            modes(CHAT1, "ask")
            r = await post(c, code="other", agent=CHAT1, target="B")
            assert r.status == 403
            await settle()
            await settle()
            assert b.seen_codes == [] and pen_of("doc-b").state()["holder"] is None
            assert pen_of("doc-b").state()["queue"] == [] and pen_of("doc-a").state()["holder"] is None
            assert not bridge.ACTIVE
        await c.close()
    run(go())


def test_turn_over_is_answered_before_the_mode(modes):
    async def go():
        c = await make_client()
        async with GatedPlugin(c) as p:
            await hello(p, "A", "doc-a")
            modes(CHAT1, "ask")
            live_chat(CHAT1, on=False)
            assert (await post(c, code="late", agent=CHAT1)).status == 409
        await c.close()
    run(go())


@pytest.fixture
def real_chat(tmp_path, monkeypatch):
    """A chat with a real stored mode (the index on disk, changed through chat.set_mode) and a real
    Session; begin_turn copies the stored mode into turn_mode as Session._do_turn does at turn start."""
    monkeypatch.setattr(chat, "SESSIONS", {})
    monkeypatch.setattr(chat, "DATA_DIR", tmp_path / "chat-data")
    monkeypatch.setattr(chat, "_INDEXES", {})
    monkeypatch.setattr(chat, "on_pen", lambda key, state: None)
    cid = chat.index("doc-a").create("t")["id"]
    agent = "chat:" + cid
    live_chat(agent)
    s = chat.SESSIONS[("doc-a", cid)] = chat.Session("doc-a", cid)    # turn_mode "edit" until a turn starts

    def begin_turn():
        s.turn_mode = chats_mod.mode_of(chat.index("doc-a").get(cid))

    async def switch(mode):
        status, _ = await chat.set_mode("doc-a", cid, mode)
        assert status == 200
    return agent, begin_turn, switch


def test_edit_to_ask_mid_turn_keeps_writing_and_the_pen_until_the_turn_ends(real_chat):
    agent, begin_turn, switch = real_chat

    async def go():
        c = await make_client()
        async with GatedPlugin(c) as p:
            await hello(p, "A", "doc-a")
            begin_turn()                                    # a turn starts in Edit
            job = asyncio.create_task(post(c, code="one", agent=agent))
            await until(lambda: len(p.held) == 1, what="first write")
            await p.release()
            assert (await job).status == 200
            await switch("ask")                             # the designer switches while the turn runs
            assert chats_mod.mode_of(chat.index("doc-a").get(agent[5:])) == "ask"
            job = asyncio.create_task(post(c, code="two", agent=agent))
            await until(lambda: len(p.held) == 1, what="second write, same turn")
            await p.release()
            assert (await job).status == 200
            assert pen_of("doc-a").state()["holder"]["id"] == agent     # kept until the turn ends
            pen_of("doc-a").release(agent)                  # the turn ends
            begin_turn()                                    # the next turn starts in Ask
            r = await post(c, code="three", agent=agent)
            assert r.status == 403 and (await r.json())["read_only"] == "ask"
            await settle()
            assert p.seen_codes == ["one", "two"]
        await c.close()
    run(go())


def test_ask_to_edit_mid_turn_still_refuses_until_the_next_turn(real_chat):
    agent, begin_turn, switch = real_chat

    async def go():
        c = await make_client()
        async with GatedPlugin(c) as p:
            await hello(p, "A", "doc-a")
            await switch("ask")
            begin_turn()                                    # a turn starts in Ask
            assert (await post(c, code="one", agent=agent)).status == 403
            await switch("edit")                            # switched while the turn runs
            assert (await post(c, code="two", agent=agent)).status == 403
            begin_turn()                                    # the next turn starts in Edit
            job = asyncio.create_task(post(c, code="three", agent=agent))
            await until(lambda: len(p.held) == 1, what="write in the next turn")
            await p.release()
            assert (await job).status == 200
            assert p.seen_codes == ["three"]
        await c.close()
    run(go())


# ─── changes: the plugin rebuilds its name cache once per hold of the pen ────
def snaps(p):
    return [m.get("snap") is True for m in p.received if m.get("type") == "exec"]


def test_first_write_after_the_pen_sends_snap():
    async def go():
        c = await make_client()
        async with GatedPlugin(c) as p:
            await hello(p, "A", "doc-a")
            for i in range(2):
                job = asyncio.create_task(post(c, code=f"c{i}", agent=CHAT1))
                await until(lambda: len(p.held) == 1, what="exec")
                await p.release()
                assert (await job).status == 200
            assert snaps(p) == [True, False]                  # the second exec of the same hold: no snap
            pen_of("doc-a").release(CHAT1)                    # the turn ended; the next hold starts over
            job = asyncio.create_task(post(c, code="c2", agent=CHAT1))
            await until(lambda: len(p.held) == 1, what="exec")
            await p.release()
            await job
            assert snaps(p) == [True, False, True]
            pen_of("doc-a").release(CHAT1)
            for kw in ({"agent": "terminal-x"}, {"agent": CHAT2, "parallel": True}):
                job = asyncio.create_task(post(c, code="t", **kw))
                await until(lambda: len(p.held) == 1, what="exec")
                await p.release()
                await job
            assert snaps(p)[3:] == [False, False]             # a terminal and a read never ask for it
        await c.close()
    run(go())
