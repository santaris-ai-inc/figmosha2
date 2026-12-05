"""The pen: one writer at a time per document.

    pytest tests/test_pen.py
"""
import asyncio
import time

import pen

run = asyncio.run


async def waiting(p, who, wait=1.0):
    """Start an acquire and let it reach the queue."""
    t = asyncio.ensure_future(p.acquire(who, who, wait))
    await asyncio.sleep(0)
    return t


def ids(p):
    return [e["id"] for e in p.state()["queue"]]


def test_free_pen_is_granted_at_once():
    async def go():
        p = pen.get("d")
        assert await p.acquire("chat:c1", "A", 1) is True
        assert p.state()["holder"]["id"] == "chat:c1"
    run(go())


def test_holder_can_acquire_again():
    async def go():
        p = pen.get("d")
        await p.acquire("a", "A", 1)
        assert await p.acquire("a", "A", 1) is True
        assert p.state()["queue"] == []
    run(go())


def test_second_writer_waits_then_gets_it():
    async def go():
        p = pen.get("d")
        await p.acquire("a", "A", 1)
        b = await waiting(p, "b")
        assert not b.done() and ids(p) == ["b"]
        assert p.release("a") is True
        assert await b is True
        assert p.state()["holder"]["id"] == "b"
        assert ids(p) == []
    run(go())


def test_queue_is_first_come_first_served():
    async def go():
        p = pen.get("d")
        await p.acquire("a", "A", 1)
        b = await waiting(p, "b")
        c = await waiting(p, "c")
        p.release("a")
        assert await b is True and not c.done()
        p.release("b")
        assert await c is True
        assert p.state()["holder"]["id"] == "c"
    run(go())


def test_wait_times_out_and_keeps_the_place(monkeypatch):
    async def go():
        monkeypatch.setattr(pen, "PEN_KEEP", 0.05)
        p = pen.get("d")
        await p.acquire("a", "A", 1)
        assert await p.acquire("b", "B", 0.01) is False
        assert ids(p) == ["b"]
    run(go())


def test_kept_place_is_lost_after_keep(monkeypatch):
    async def go():
        monkeypatch.setattr(pen, "PEN_KEEP", 0.05)
        p = pen.get("d")
        await p.acquire("a", "A", 1)
        assert await p.acquire("b", "B", 0.01) is False
        c = await waiting(p, "c")
        await asyncio.sleep(0.07)
        p.release("a")
        assert await c is True
        assert p.state()["holder"]["id"] == "c"
        assert ids(p) == []
    run(go())


def test_released_to_absent_head_is_reserved(monkeypatch):
    async def go():
        monkeypatch.setattr(pen, "PEN_KEEP", 0.05)
        p = pen.get("d")
        await p.acquire("a", "A", 1)
        assert await p.acquire("b", "B", 0.01) is False
        c = await waiting(p, "c")
        p.release("a")
        assert p.state()["holder"] is None and not c.done()
        assert await p.acquire("b", "B", 1) is True
        assert p.state()["holder"]["id"] == "b" and not c.done()
    run(go())


def test_reserved_pen_passes_on_when_head_does_not_return(monkeypatch):
    async def go():
        monkeypatch.setattr(pen, "PEN_KEEP", 0.05)
        p = pen.get("d")
        await p.acquire("a", "A", 1)
        assert await p.acquire("b", "B", 0.01) is False
        c = await waiting(p, "c")
        p.release("a")
        assert await asyncio.wait_for(c, 1) is True
        assert p.state()["holder"]["id"] == "c"
    run(go())


def test_leave_drops_the_place():
    async def go():
        p = pen.get("d")
        await p.acquire("a", "A", 1)
        b = await waiting(p, "b")
        p.leave("b")
        assert await b is False
        assert ids(p) == []
    run(go())


def test_cancelled_acquire_drops_the_place():
    async def go():
        p = pen.get("d")
        await p.acquire("a", "A", 1)
        b = await waiting(p, "b")
        b.cancel()
        await asyncio.sleep(0)
        assert ids(p) == []
    run(go())


def test_release_by_non_holder_is_ignored():
    async def go():
        p = pen.get("d")
        await p.acquire("a", "A", 1)
        assert p.release("x") is False
        assert p.state()["holder"]["id"] == "a"
    run(go())


def test_listener_sees_every_change():
    async def go():
        seen = []
        pen.on_change(lambda key, st: seen.append((key, st)))
        p = pen.get("d")
        await p.acquire("a", "A", 1)
        assert seen[-1][0] == "d" and seen[-1][1]["holder"]["id"] == "a"
        b = await waiting(p, "b")
        assert [e["id"] for e in seen[-1][1]["queue"]] == ["b"]
        n = len(seen)
        p.release("a")
        await b
        assert len(seen) > n and seen[-1][1]["holder"]["id"] == "b"
    run(go())


def test_writes_are_logged_in_order():
    p = pen.get("d")
    p.wrote("a")
    p.wrote("b")
    w = p.state()["writes"]
    assert [x["id"] for x in w] == ["a", "b"]
    assert all("t" in x for x in w)


def test_writes_keep_the_last_fifty():
    p = pen.get("d")
    for i in range(60):
        p.wrote(str(i))
    w = p.state()["writes"]
    assert len(w) == 50 and w[-1]["id"] == "59"


def test_grant_then_cancel_does_not_keep_the_pen():
    async def go():
        p = pen.get("d")
        await p.acquire("a", "A", 1)
        b = await waiting(p, "b")
        c = await waiting(p, "c")
        p.release("a")      # b is granted, its task has not resumed yet
        b.cancel()
        assert await c is True
        assert p.state()["holder"]["id"] == "c"
    run(go())


def test_grant_then_cancel_frees_the_pen_when_alone():
    async def go():
        p = pen.get("d")
        await p.acquire("a", "A", 1)
        b = await waiting(p, "b")
        p.release("a")
        b.cancel()
        await asyncio.sleep(0)
        assert p.state()["holder"] is None
    run(go())


def test_cancelled_waiter_is_never_made_holder():
    async def go():
        p = pen.get("d")
        await p.acquire("a", "A", 1)
        b = await waiting(p, "b")
        b.cancel()
        await asyncio.sleep(0)
        p.queue.append({"id": "b", "label": "B", "waiter": b_fut(), "absent_until": None})
        p.release("a")
        assert p.state()["holder"] is None
    def b_fut():
        f = asyncio.get_running_loop().create_future()
        f.cancel()
        return f
    run(go())


def test_listener_sees_an_expired_place_while_pen_is_held(monkeypatch):
    async def go():
        monkeypatch.setattr(pen, "PEN_KEEP", 0.05)
        seen = []
        pen.on_change(lambda key, st: seen.append(st))
        p = pen.get("d")
        await p.acquire("a", "A", 1)
        assert await p.acquire("b", "B", 0.01) is False
        assert [e["id"] for e in seen[-1]["queue"]] == ["b"]
        await asyncio.sleep(0.08)
        assert seen[-1]["queue"] == [] and seen[-1]["holder"]["id"] == "a"
    run(go())


def test_concurrent_acquires_by_one_id_share_the_wait():
    async def go():
        p = pen.get("d")
        await p.acquire("a", "A", 1)
        b1 = await waiting(p, "b", 0.3)
        b2 = await waiting(p, "b", 0.3)
        asyncio.get_running_loop().call_later(0.15, p.release, "a")
        assert await asyncio.wait_for(b1, 2) is True
        assert await asyncio.wait_for(b2, 2) is True
        assert p.state()["holder"]["id"] == "b"
    run(go())


def test_concurrent_acquires_by_one_id_both_wait_the_whole_budget():
    async def go():
        p = pen.get("d")
        await p.acquire("a", "A", 1)
        t0 = time.monotonic()
        b1 = await waiting(p, "b", 0.3)
        b2 = await waiting(p, "b", 0.3)
        assert await asyncio.wait_for(b1, 2) is False
        assert await asyncio.wait_for(b2, 2) is False
        assert time.monotonic() - t0 >= 0.25
        assert ids(p) == ["b"]          # kept its place
    run(go())


def test_one_of_two_shared_waiters_leaving_keeps_the_other_waiting():
    async def go():
        p = pen.get("d")
        await p.acquire("a", "A", 1)
        b1 = await waiting(p, "b", 5)
        b2 = await waiting(p, "b", 5)
        b1.cancel()
        await asyncio.sleep(0)
        assert not b2.done() and ids(p) == ["b"]
        p.release("a")
        assert await asyncio.wait_for(b2, 2) is True
    run(go())


def test_a_write_notifies_listeners():
    async def go():
        events = []
        pen.on_change(lambda k, st: events.append(st))
        p = pen.get("d")
        await p.acquire("a", "A", 1)
        n = len(events)
        p.wrote("a")
        p.wrote("a")
        assert len(events) == n + 2 and events[-1]["writes"]
    run(go())


def test_retry_of_a_timed_out_waiter_is_not_a_new_event(monkeypatch):
    async def go():
        events = []
        pen.on_change(lambda k, st: events.append(st))
        p = pen.get("d")
        await p.acquire("a", "A", 1)
        assert await p.acquire("b", "B", 0.01) is False
        n = len(events)
        assert await p.acquire("b", "B", 0.01) is False
        assert await p.acquire("b", "B", 0.01) is False
        assert len(events) == n
        assert ids(p) == ["b"]
        p.release("a")
        assert p.state()["holder"] is None and p.reserved == "b"
        assert await p.acquire("b", "B", 0.01) is True
    run(go())
