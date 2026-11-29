"""Symphony Web's session stream: every event of a held session, between runs too, and history from its transcript."""

import asyncio
import time
import threading
import http.client

import pytest
from core_server import RunContext, RunManager
from core_server.runs import ManagedEventSink, RunRecord

from coding_agent.addons.persistence import active_session_ids
from coding_agent.web import backend
from coding_agent.web import backend as web_backend
from coding_agent.web.backend import CodingAgentBackend
from coding_agent.web.stream import SessionSink, SessionStream, StreamGone
from web_harness import PNG, Web, ended, open_session, request, session_events, start, status_of
import uuid


@pytest.mark.slow
def test_the_session_stream_carries_every_run_and_each_end(web):
    sid = open_session(web)
    first = start(web, sid, "Say hello")
    seen = session_events(web, sid, ended(first))
    kinds = [kind for _, kind, _ in seen]
    assert kinds[0] == "run_started" and "text_delta" in kinds and kinds[-1] == "done"
    assert seen[-1][2] == {"run_id": first, "status": "completed", "error": None}
    assert [number for number, _, _ in seen] == list(range(1, len(seen) + 1))
    # Last-Event-ID resumes after the given event.
    hold = web.backend.sessions[sid].sink.stream.hold
    resumed = session_events(web, sid, ended(first), headers={"Last-Event-ID": f"{sid}:{hold}:2"})
    assert resumed[0][0] == 3
    # A failed run's end names it as the stdio error frame did: "Type: message".
    failed = start(web, sid, "hi", model_id="local:missing")
    end = session_events(web, sid, ended(failed), after=seen[-1][0])[-1][2]
    assert end["status"] == "failed" and end["error"].startswith("ValueError: ")


@pytest.mark.slow
def test_a_background_subagent_reaches_the_page_after_its_parent_run_ends(web):
    sid = open_session(web)
    run = start(web, sid, "delegate the work")
    seen = session_events(
        web, sid, lambda seen: any(kind == "agent_completed" for _, kind, _ in seen), timeout=30
    )
    kinds = [kind for _, kind, _ in seen]
    # The parent's run ended first; the child's later output still arrives on the session stream.
    assert kinds.index("done") < kinds.index("agent_completed")
    assert status_of(web, run)["status"] == "completed"
    child = next(body for _, kind, body in seen if kind == "agent_completed")
    assert child["label"] == "Helper"


@pytest.mark.slow
def test_a_held_session_reads_its_saved_history_however_many_runs_were_forgotten(web):
    # As if a thousand runs had finished since: the manager keeps one.
    web.backend.manager = RunManager(max_finished_runs=1)
    sid = open_session(web)
    runs = [start(web, sid, text) for text in ("one", "two", "three")]
    assert status_of(web, runs[-1])["status"] == "completed"
    assert request(web, f"/api/runs/{runs[0]}")[0] == 404
    view = request(web, f"/api/sessions/{sid}")[1]
    assert [m["content"] for m in view["messages"] if m["role"] == "user"] == ["one", "two", "three"]


@pytest.mark.slow
def test_during_a_run_the_page_gets_the_history_before_it_and_the_stream_since(web):
    sid = open_session(web)
    first = start(web, sid, "Say hello")
    before = session_events(web, sid, ended(first))
    slow = start(web, sid, "slow task")
    session_events(web, sid, lambda seen: any(kind == "run_started" for _, kind, _ in seen), after=before[-1][0])
    view = request(web, f"/api/sessions/{sid}")[1]
    assert view["running"] == slow and view["cursor"] == before[-1][0]
    assert [m["content"] for m in view["messages"] if m["role"] == "user"] == ["Say hello"]
    rest = session_events(web, sid, ended(slow), after=view["cursor"])
    assert rest[0][1] == "run_started" and rest[0][2]["prompt"] == "slow task"
    # Events from before the run started are dropped: the saved history has them.
    assert request(web, f"/api/sessions/{sid}/events?after=0")[0] == 410
    assert request(web, f"/api/sessions/{uuid.uuid4()}/events")[0] == 409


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
    from coding_agent.addons.persistence import sessions_dir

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


@pytest.mark.slow
def test_a_cursor_from_a_previous_hold_is_410(tmp_path, model, static):
    """After reopen, a cursor from the last hold is rejected even when the new stream passes that number."""

    async def first():
        backend = CodingAgentBackend(tmp_path, "local:web-test")
        live = await backend.open()
        sid = live.lease.session_id
        for k in range(5):
            await live.agent.harness.emit("tool_execution_started", {"tool_call_id": f"old{k}", "tool_name": "x"})
        old = live.sink.stream.last
        stale = live.sink.stream.event_id(old)
        await backend.shutdown()
        return sid, old, stale

    sid, old, stale = asyncio.run(first())
    web = Web(tmp_path, static)
    try:
        assert request(web, f"/api/sessions/{sid}/resume", {})[0] == 200
        live = web.backend.sessions[sid]

        async def fill():
            for k in range(8):
                await live.agent.harness.emit(
                    "tool_execution_started", {"tool_call_id": f"new{k}", "tool_name": "x"}
                )

        asyncio.run(fill())
        with pytest.raises(StreamGone):
            live.sink.stream.read(old)
        assert request(web, f"/api/sessions/{sid}/events?after={stale}")[0] == 410
        conn = http.client.HTTPConnection("127.0.0.1", web.port, timeout=5)
        conn.request(
            "GET",
            f"/api/sessions/{sid}/events",
            headers={"X-Symphony-Token": web.token, "Last-Event-ID": stale},
        )
        assert conn.getresponse().status == 410
        conn.close()
    finally:
        web.close()


@pytest.mark.slow
def test_a_full_run_queue_answers_503_and_keeps_no_images(web):
    web.backend.manager = RunManager(max_outstanding_runs=1)
    sid = open_session(web)
    slow = start(web, sid, "slow task")
    image = {"media_type": "image/png", "data_url": f"data:image/png;base64,{PNG}", "filename": "a.png"}
    uploads = web.app.state.uploads
    status, body = request(web, f"/api/sessions/{sid}/runs", {"message": "look", "attachments": [image]})
    assert status == 503 and body == {"detail": "Run capacity is full"}
    assert list(uploads.iterdir()) == []
    assert status_of(web, slow)["status"] == "completed"


def test_one_agent_failing_to_shut_down_still_releases_every_session(tmp_path, model):
    async def scenario():
        backend = CodingAgentBackend(tmp_path, "local:web-test")
        first, second = await backend.open(), await backend.open()

        async def broken() -> None:
            raise RuntimeError("stuck")

        first.agent.shutdown = broken
        await backend.shutdown()
        return {first.lease.session_id, second.lease.session_id}

    held = asyncio.run(scenario())
    assert not held & active_session_ids()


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
def test_prompts_sent_together_run_one_after_another_in_order(web):
    sid = open_session(web)
    runs = [start(web, sid, f"slow {n}") for n in range(4)]
    seen = session_events(web, sid, ended(runs[-1]), timeout=60)
    assert [body["run_id"] for _, kind, body in seen if kind == "done"] == runs
    assert [body["prompt"] for _, kind, body in seen if kind == "run_started"] == [f"slow {n}" for n in range(4)]


@pytest.mark.slow
def test_an_agent_that_cannot_start_leaves_the_session_free(web, monkeypatch):
    def broken(*args, **kwargs):
        raise RuntimeError("no provider")

    monkeypatch.setattr(backend, "build_agent", broken)
    status, body = request(web, "/api/sessions", {})
    assert status == 503 and "no provider" in body["detail"]
    assert active_session_ids() == set()


@pytest.mark.slow
def test_an_open_session_stream_does_not_delay_shutdown(web):
    from coding_agent.web.server import SHUTDOWN_GRACE_SECONDS

    sid = open_session(web)
    started = threading.Event()

    def hold():
        conn = http.client.HTTPConnection("127.0.0.1", web.port, timeout=15)
        conn.request("GET", f"/api/sessions/{sid}/events?after=0", headers={"X-Symphony-Token": web.token})
        response = conn.getresponse()
        started.set()
        response.read()
        conn.close()

    holder = threading.Thread(target=hold, daemon=True)
    holder.start()
    assert started.wait(5), "session stream did not open"
    t0 = time.monotonic()
    web.close()
    elapsed = time.monotonic() - t0
    assert elapsed < SHUTDOWN_GRACE_SECONDS, f"shutdown waited {elapsed:.2f}s"
    holder.join(timeout=2)
    assert not holder.is_alive()

