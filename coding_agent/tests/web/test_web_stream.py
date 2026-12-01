"""The session stream's numbering, in-memory cursor, and hold ids."""

import asyncio
import http.client

import pytest
from core_server import RunContext
from core_server.runs import ManagedEventSink, RunRecord

from coding_agent.web import backend as web_backend
from coding_agent.web.backend import CodingAgentBackend
from coding_agent.web.stream import SessionSink, SessionStream, StreamGone, parse_cursor
from web_harness import Web, request


def test_session_stream_numbers_events_trims_and_ends_readers():
    async def scenario():
        stream = SessionStream()
        for n in range(3):
            stream.publish("text_delta", {"delta": str(n)})
        reader = stream.read(1)
        got = [await anext(reader), await anext(reader)]
        stream.trim(2)
        with pytest.raises(StreamGone):
            stream.read(0)
        late = stream.read(3)
        waiting = asyncio.ensure_future(anext(late))
        await asyncio.sleep(0)
        stream.publish("done", {"run_id": "r"})
        new = await waiting
        stream.close()
        rest = [item async for item in late]
        return [n for n, _ in got], stream.first, new[0], rest

    assert asyncio.run(scenario()) == ([2, 3], 3, 4, [])


def test_the_session_stream_drops_retained_events_on_the_next_publish():
    stream = SessionStream()
    for n in range(3):
        stream.publish("text_delta", {"delta": str(n)})
    stream.keep_after(stream.last)
    assert stream.first == 1 and stream.last == 3
    stream.publish("agent_completed", {"label": "Helper"})
    assert stream.first == 4 and stream.last == 4
    with pytest.raises(StreamGone):
        stream.read(1)


def test_a_cursor_ordinal_that_is_not_plain_digits_is_gone():
    stream = SessionStream("sid")
    hold = stream.hold
    for ordinal in ("-1", "+5", " 5", "5 ", ""):
        with pytest.raises(StreamGone):
            parse_cursor(f"sid:{hold}:{ordinal}", stream)
    assert parse_cursor(f"sid:{hold}:0", stream) == 0
    assert parse_cursor(f"sid:{hold}:5", stream) == 5


def test_identical_events_each_arrive_once_across_the_history_stream_boundary(tmp_path, model):
    """Two identical saved events: the first is in the history through cursor n,
    the second arrives only on the live stream as n+1."""

    async def scenario():
        backend = CodingAgentBackend(tmp_path, "local:web-test")
        live = await backend.open()
        sid = live.lease.session_id
        body = {"tool_call_id": "t", "delta": "same output", "session_id": sid}
        await live.store.append_event(event_type="tool_execution_output", payload=dict(body))
        await live.sink.deliver("tool_execution_output", dict(body))
        await live.store.append_event(event_type="tool_execution_output", payload=dict(body))
        view = await live.view()
        shown = [payload["delta"] for kind, payload in view["events"] if kind == "tool_execution_output"]
        # The second event is saved but not yet published: history stops at the
        # recorded cursor, so it is not shown twice when it arrives on the stream.
        await live.sink.deliver("tool_execution_output", dict(body))
        number, event = await anext(live.sink.stream.read(view["cursor"]))
        after = await live.view()
        later = [payload["delta"] for kind, payload in after["events"] if kind == "tool_execution_output"]
        await backend.shutdown()
        return shown, view["cursor"], number, event.event_type, event.payload["delta"], later, after["cursor"]

    shown, cursor, number, kind, delta, later, end = asyncio.run(scenario())
    assert shown == ["same output"] and cursor == 1
    assert (number, kind, delta) == (2, "tool_execution_output", "same output")
    assert later == ["same output", "same output"] and end == 2


def _event_seqs(events):
    return [payload.get("seq") for kind, payload in events if isinstance(payload, dict) and payload.get("seq") is not None]


def test_concurrent_emits_keep_history_and_the_stream_consistent(tmp_path, model):
    async def scenario():
        backend = CodingAgentBackend(tmp_path, "local:web-test")
        live = await backend.open()
        bad = 0
        for i in range(20):
            await asyncio.gather(
                *(
                    live.agent.harness.emit(
                        "tool_execution_started", {"tool_call_id": f"t{i}-{k}", "tool_name": "x"}
                    )
                    for k in range(3)
                )
            )
            view = await live.view()
            tail = [
                event.payload.get("seq")
                for n, event in enumerate(live.sink.stream.events, start=live.sink.stream.first)
                if n > view["cursor"]
            ]
            journal = _event_seqs(await live.store.load_events(session_id=live.lease.session_id))
            hist = _event_seqs(view["events"])
            seen = hist + [seq for seq in tail if seq is not None]
            if sorted(seen) != sorted(journal) or len(set(seen)) != len(seen):
                bad += 1
        await backend.shutdown()
        return bad

    assert asyncio.run(scenario()) == 0


def test_a_view_started_before_an_event_still_includes_it(tmp_path, model, monkeypatch):
    original = web_backend.session_records

    async def slow(store, sid):
        records = await original(store, sid)
        await asyncio.sleep(0.2)
        return records

    async def scenario():
        backend = CodingAgentBackend(tmp_path, "local:web-test")
        live = await backend.open()
        await live.agent.harness.emit("tool_execution_started", {"tool_call_id": "before", "tool_name": "x"})
        monkeypatch.setattr(web_backend, "session_records", slow)
        viewing = asyncio.create_task(live.view())
        await asyncio.sleep(0.05)
        await live.agent.harness.emit("tool_execution_started", {"tool_call_id": "during", "tool_name": "x"})
        view = await viewing
        tail = [
            event.payload.get("tool_call_id")
            for n, event in enumerate(live.sink.stream.events, start=live.sink.stream.first)
            if n > view["cursor"]
        ]
        hist = [payload.get("tool_call_id") for kind, payload in view["events"] if kind == "tool_execution_started"]
        await backend.shutdown()
        return hist, tail

    hist, tail = asyncio.run(scenario())
    assert "during" in hist or "during" in tail


def test_reopening_a_session_shows_the_full_journal(tmp_path, model):
    async def first():
        backend = CodingAgentBackend(tmp_path, "local:web-test")
        live = await backend.open()
        sid = live.lease.session_id
        for k in range(3):
            await live.agent.harness.emit(
                "tool_execution_started", {"tool_call_id": f"o{k}", "tool_name": "x"}
            )
        await backend.shutdown()
        return sid

    async def second(sid):
        backend = CodingAgentBackend(tmp_path, "local:web-test")
        live = await backend.open(sid)
        view = await live.view()
        journal = await live.store.load_events(session_id=sid)
        await backend.shutdown()
        return len(view["events"]), len(journal), view["cursor"]

    shown, total, cursor = asyncio.run(second(asyncio.run(first())))
    assert shown == total and cursor == 0


@pytest.mark.slow
def test_a_leftover_cursor_file_does_not_block_resume(tmp_path, model, static):
    async def make():
        backend = CodingAgentBackend(tmp_path, "local:web-test")
        live = await backend.open()
        sid = live.lease.session_id
        await live.agent.harness.emit("tool_execution_started", {"tool_call_id": "a", "tool_name": "x"})
        await backend.shutdown()
        return sid

    sid = asyncio.run(make())
    from coding_agent.addons.persistence.jsonl import sessions_dir

    (sessions_dir(tmp_path, client="web") / sid / "cursor.json").write_text("{not json")
    web = Web(tmp_path, static)
    try:
        status, body = request(web, f"/api/sessions/{sid}/resume", {})
        assert status == 200, body
        view = request(web, f"/api/sessions/{sid}")[1]
        assert len([e for e in view["events"] if e[0] == "tool_execution_started"]) == 1
    finally:
        web.close()


def test_unsaved_is_the_journal_skip_set():
    from coding_agent.addons.persistence.jsonl import SKIP_EVENTS
    from coding_agent.web.stream import UNSAVED

    assert UNSAVED is SKIP_EVENTS


def test_child_events_do_not_inflate_the_parent_saved_count(tmp_path, model):
    """A child shares the parent's sink but journals under its own session_id."""

    async def scenario():
        backend = CodingAgentBackend(tmp_path, "local:web-test")
        live = await backend.open()
        sid = live.lease.session_id
        await live.agent.harness.emit("tool_execution_started", {"tool_call_id": "p1", "tool_name": "x"})
        child = {"tool_call_id": "c1", "tool_name": "x", "session_id": "child-sess", "agent_id": "child", "parent_id": "root"}
        await live.store.append_event(event_type="tool_execution_started", payload=dict(child))
        await live.sink.emit("tool_execution_started", dict(child))
        journal_len = len(await live.store.load_events(session_id=sid))
        saved = live.sink.saved
        e = {"tool_call_id": "E", "tool_name": "x", "session_id": sid}
        await live.store.append_event(event_type="tool_execution_started", payload=dict(e))
        view = await live.view()
        await live.sink.emit("tool_execution_started", dict(e))
        hist = [p.get("tool_call_id") for k, p in view["events"] if k == "tool_execution_started"]
        tail = [
            ev.payload.get("tool_call_id")
            for n, ev in zip(range(live.sink.stream.first, 10**9), live.sink.stream.events)
            if n > view["cursor"]
        ]
        await backend.shutdown()
        return saved, journal_len, hist, tail

    saved, journal_len, hist, tail = asyncio.run(scenario())
    assert saved == journal_len
    assert (hist + tail).count("E") == 1


def test_the_session_sink_publishes_between_runs_and_hands_runs_their_events():
    async def scenario():
        sink = SessionSink()
        record = RunRecord(run_id="r", context=RunContext(session_id="s"))
        await sink.deliver("agent_completed", {"agent_id": "child"})
        sink.run = ManagedEventSink(record)
        await sink.deliver("text_delta", {"delta": "x"})
        return [event.event_type for event in sink.stream.events], [event.event_type for event in record.events]

    assert asyncio.run(scenario()) == (["agent_completed", "text_delta"], ["text_delta"])


@pytest.mark.slow
def test_a_cursor_from_a_previous_hold_is_410(tmp_path, model, static):
    """After reopen, a cursor from the last hold is rejected even when the new stream passes that number."""

    async def first():
        backend = CodingAgentBackend(tmp_path, "local:web-test")
        live = await backend.open()
        sid = live.lease.session_id
        for k in range(5):
            await live.agent.harness.emit("tool_execution_started", {"tool_call_id": f"old{k}", "tool_name": "x"})
        n = live.sink.stream.last
        stale = live.sink.stream.event_id(n)
        await backend.shutdown()
        return sid, n, stale

    def status(web, sid, after=None, last_event_id=None):
        headers = {"X-Symphony-Token": web.token}
        if last_event_id:
            headers["Last-Event-ID"] = last_event_id
        path = f"/api/sessions/{sid}/events"
        if after is not None:
            path = f"{path}?after={after}"
        conn = http.client.HTTPConnection("127.0.0.1", web.port, timeout=5)
        conn.request("GET", path, headers=headers)
        code = conn.getresponse().status
        conn.close()
        return code

    sid, old, stale = asyncio.run(first())
    web = Web(tmp_path, static)
    try:
        assert request(web, f"/api/sessions/{sid}/resume", {})[0] == 200
        live = web.backend.sessions[sid]
        early = status(web, sid, after=stale)

        async def fill():
            for k in range(8):
                await live.agent.harness.emit(
                    "tool_execution_started", {"tool_call_id": f"new{k}", "tool_name": "x"}
                )

        asyncio.run(fill())
        assert live.sink.stream.last > old
        assert early == 410
        assert status(web, sid, after=stale) == 410
        assert status(web, sid, last_event_id=stale) == 410
        assert status(web, sid, after=old) == 410
        assert status(web, sid, after="") == 410
    finally:
        web.close()
