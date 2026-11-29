"""Symphony Web's session stream: every event of a held session, between runs too, and history from its transcript."""

import asyncio
import time
import threading
import http.client
import uuid

import pytest
from core_server import RunManager

from coding_agent.addons.persistence import active_session_ids
from coding_agent.web import backend
from coding_agent.web.backend import CodingAgentBackend
from web_harness import PNG, ended, open_session, request, session_cursor, session_events, start, status_of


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


def _events_status(web, sid, *, after=None, last_event_id=None):
    headers = {"X-Symphony-Token": web.token}
    if last_event_id:
        headers["Last-Event-ID"] = last_event_id
    path = f"/api/sessions/{sid}/events"
    if after is not None:
        path = f"{path}?after={after}"
    conn = http.client.HTTPConnection("127.0.0.1", web.port, timeout=5)
    conn.request("GET", path, headers=headers)
    status = conn.getresponse().status
    conn.close()
    return status


@pytest.mark.slow
def test_a_session_stream_without_a_cursor_is_410(web):
    sid = open_session(web)
    assert _events_status(web, sid) == 410


@pytest.mark.slow
def test_last_event_id_alone_follows_the_session_stream(web):
    sid = open_session(web)
    first = start(web, sid, "Say hello")
    seen = session_events(web, sid, ended(first))
    hold = web.backend.sessions[sid].sink.stream.hold
    assert _events_status(web, sid, last_event_id=f"{sid}:{hold}:{seen[0][0]}") == 200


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
    assert request(web, f"/api/sessions/{sid}/events?after={session_cursor(web, sid, 0)}")[0] == 410
    assert request(web, f"/api/sessions/{uuid.uuid4()}/events")[0] == 409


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
        conn.request(
            "GET",
            f"/api/sessions/{sid}/events?after={session_cursor(web, sid, 0)}",
            headers={"X-Symphony-Token": web.token},
        )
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
