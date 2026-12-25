"""Symphony Web over core_server: HTTP policy, sessions, runs and the real in-process agents."""

import asyncio
import http.client
import socket
import subprocess
import time
import uuid

import pytest
from coding_agent.addons.persistence.active import active_session_ids, claim_session
from coding_agent.addons.persistence.jsonl import JsonlPersistence, sessions_dir
from core_ai.models import ModelInfo, register_model, unregister_model
from web_harness import Web, events, open_session, request, start, status_of, wait_for


@pytest.mark.slow
def test_security_policy(web):
    assert request(web)[0] == 200
    for headers in [
        {"Origin": "https://evil.example"},
        {"Host": "evil.example"},
        {"Sec-Fetch-Site": "cross-site"},
        {"X-Symphony-Token": "bad"},
    ]:
        assert request(web, headers=headers)[0] == 403
        assert request(web, data={}, headers=headers)[0] == 403
        # core_server's own routes sit behind the same policy.
        assert request(web, "/api/models", headers=headers)[0] == 403
        assert request(web, "/api/runs", {"message": "hi"}, headers=headers)[0] == 403
    assert request(web, data={}, headers={"Content-Type": "text/plain"})[0] == 403
    status, body = request(web, "/api/models", headers={"X-Symphony-Token": ""})
    assert status == 403 and body == {"detail": "Invalid capability"}
    # The event stream takes the token in its query, as EventSource cannot send headers.
    assert request(web, f"/api/models?token={web.token}", headers={"X-Symphony-Token": ""})[0] == 200
    assert request(web, "/../server.py")[0] == 404
    assert request(web, "/api/nothing")[0] == 404
    for path in ["/docs", "/openapi.json"]:
        assert request(web, path)[0] == 404
    conn = http.client.HTTPConnection("127.0.0.1", web.port, timeout=10)
    conn.request("GET", "/")
    response = conn.getresponse()
    assert response.status == 200 and b"Symphony Web" in response.read()
    assert response.headers["Content-Security-Policy"].startswith("default-src 'self'")
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert response.headers["Referrer-Policy"] == "no-referrer"
    assert response.headers["Cache-Control"] == "no-store"
    conn.close()
    # Mutations are bounded: 1 MiB, or the image limit for a run with images.
    conn = http.client.HTTPConnection("127.0.0.1", web.port, timeout=10)
    conn.putrequest("POST", "/api/sessions")
    for name, value in {"X-Symphony-Token": web.token, "Content-Type": "application/json",
                        "Content-Length": str(2 * 1024 * 1024)}.items():
        conn.putheader(name, value)
    conn.endheaders()
    assert conn.getresponse().status == 413
    conn.close()


@pytest.mark.slow
def test_runs_stream_replay_and_persist_through_core_server(web):
    sid = open_session(web)
    run = start(web, sid, "Say hello")
    found = events(web, run)
    kinds = [kind for _, kind, _ in found]
    assert kinds[0] == "run_started" and "text_delta" in kinds and "run_completed" in kinds
    assert [event_id for event_id, _, _ in found] == [f"{run}:{n}" for n in range(1, len(found) + 1)]
    assert status_of(web, run)["status"] == "completed"
    assert events(web, run, last_event_id=f"{run}:1")[0][0] == f"{run}:2"
    # A refresh reads the saved transcript, and follows the session stream from its cursor.
    view = request(web, f"/api/sessions/{sid}")[1]
    assert view["owned"] and view["model"] == "local:web-test" and view["running"] == ""
    assert [m["content"] for m in view["messages"] if m["role"] != "system"] == ["Say hello", "Web task completed"]
    assert view["cursor"] >= len(found)
    # The agent saved the turn in the web client's store.
    listing = request(web)[1]
    [item] = [item for item in listing if item["session_id"] == sid]
    assert item["owned"] and item["active"] and item["client"] == "web"
    second = start(web, sid, "Continue")
    assert status_of(web, second)["status"] == "completed"
    view = request(web, f"/api/sessions/{sid}")[1]
    assert [m["content"] for m in view["messages"] if m["role"] == "user"] == ["Say hello", "Continue"]


@pytest.mark.slow
def test_runs_only_reach_sessions_this_server_holds(web):
    status, data = request(web, "/api/runs", {"message": "hi", "session_id": str(uuid.uuid4())})
    assert status == 409 and data["detail"] == "Resume session first"
    assert request(web, "/api/runs", {"message": "hi"})[0] == 409
    assert request(web, f"/api/sessions/{uuid.uuid4()}/resume", {})[0] == 404
    assert request(web, "/api/sessions/not-a-uuid")[0] == 422


@pytest.mark.slow
def test_two_sessions_run_side_by_side_in_one_process(web):
    first, second = open_session(web), open_session(web)
    assert first != second
    assert {first, second} <= active_session_ids()
    runs = [start(web, first, "slow one"), start(web, second, "slow two")]
    states = [status_of(web, run) for run in runs]
    assert [state["status"] for state in states] == ["completed", "completed"]
    # Each session's lock is its own: the runs overlapped.
    assert states[1]["started_at"] < states[0]["finished_at"]
    agents = [web.backend.sessions[sid].agent for sid in (first, second)]
    assert agents[0] is not agents[1] and agents[0].session_id == first and agents[1].session_id == second
    for sid in (first, second):
        history = request(web, f"/api/sessions/{sid}")
        assert history[0] == 200


@pytest.mark.slow
def test_workspace_info_and_models(tmp_path, model, static):
    subprocess.run(["git", "init", "-q", "-b", "web-branch", str(tmp_path)], check=True)
    web = Web(tmp_path, static)
    try:
        status, info = request(web, "/api/info")
        assert status == 200, info
        assert info["path"] == str(tmp_path) and info["name"] == tmp_path.name and info["branch"] == "web-branch"
        status, catalog = request(web, "/api/models")
        assert status == 200, catalog
        # core_server's registry for the chat SDK picker; the server's model is the default.
        assert catalog["defaultProviderId"] == "local"
        local = next(p for p in catalog["providers"] if p["id"] == "local")
        assert local["defaultModel"] == "local:web-test"
        assert any(m["id"] == "local:web-test" for m in local["models"])
        assert all(isinstance(m.get("contextWindow", 1), int) for p in catalog["providers"] for m in p["models"])
    finally:
        web.close()


@pytest.mark.slow
def test_model_and_effort_apply_per_run_and_runs_queue(web):
    sid = open_session(web, model="local:web-test")
    assert request(web, f"/api/sessions/{sid}")[1]["model"] == "local:web-test"
    assert request(web, "/api/sessions", {"model": 7})[0] == 422
    assert request(web, "/api/sessions", {"model": "nowhere:model"})[0] == 422
    # The agent rejects a model its registry does not list; the session stays usable.
    missing = start(web, sid, "hi", model_id="local:missing")
    state = status_of(web, missing)
    assert state["status"] == "failed" and "unknown model" in state["error"]
    assert request(web, "/api/runs", {"message": "hi", "session_id": sid, "reasoning_effort": "huge"})[0] == 422
    register_model(ModelInfo(
        id="web-test", provider="local", api="chat_completions", reasoning=True, thinking_level_map=(("high", "high"),)
    ))
    try:
        state = status_of(web, start(web, sid, "hi", reasoning_effort="minimal"))
    finally:
        unregister_model("local", "web-test")
    assert state["status"] == "failed" and "Unsupported reasoning effort" in state["error"]
    high = start(web, sid, "hi", reasoning_effort="high")
    assert status_of(web, high)["status"] == "completed"
    assert web.backend.sessions[sid].agent.harness.reasoning_effort == "high"
    # A prompt sent during a run waits for it, behind the session's lock.
    slow = start(web, sid, "slow hi")
    queued = start(web, sid, "after")
    assert request(web, f"/api/runs/{queued}")[1]["status"] == "queued"
    assert status_of(web, slow)["status"] == "completed"
    assert status_of(web, queued)["status"] == "completed"


@pytest.mark.slow
def test_slash_commands_run_without_the_model(web):
    sid = open_session(web)
    run = start(web, sid, "/status")
    found = events(web, run)
    assert [kind for _, kind, _ in found] == ["text_delta"]
    assert f"Session: {sid}" in found[0][2]["delta"]
    assert status_of(web, run)["status"] == "completed"


@pytest.mark.slow
def test_approval_answer_and_interrupt_through_run_control(web):
    (web.workspace / "web-result.txt").write_text("Original content\n")
    sid = open_session(web)
    run = start(web, sid, "write a file")
    seen = wait_for(web, run, lambda seen: any(k in {"question_asked", "run_completed"} for k, _ in seen))
    questions = [payload for kind, payload in seen if kind == "question_asked"]
    if questions:
        question = questions[0]
        assert question["kind"] == "approval" and question["choices"]
        stale = request(web, f"/api/runs/{run}/answer", {"request_id": "unknown", "value": "yes"})
        assert stale[0] == 409
        answer = {"request_id": question["request_id"], "value": question["choices"][0]}
        assert request(web, f"/api/runs/{run}/answer", answer)[0] == 204
    assert status_of(web, run)["status"] == "completed"
    assert (web.workspace / "web-result.txt").read_text() == "Web works\n"
    kinds = [kind for _, kind, _ in events(web, run)]
    assert "tool_execution_completed" in kinds
    # A finished run has no question and no turn to stop.
    assert request(web, f"/api/runs/{run}/interrupt", {})[1] == {"interrupted": False}
    slow = start(web, sid, "slow task")
    queued = start(web, sid, "queued task")
    wait_for(web, slow, lambda seen: any(kind == "run_started" for kind, _ in seen))
    assert request(web, f"/api/runs/{queued}/interrupt", {})[1] == {"interrupted": True}
    assert status_of(web, queued)["status"] == "cancelled"
    assert request(web, f"/api/runs/{slow}/interrupt", {})[1] == {"interrupted": True}
    assert status_of(web, slow)["status"] == "cancelled"
    answering = start(web, sid, "slow task")
    wait_for(web, answering, lambda seen: any(kind == "turn_started" for kind, _ in seen))
    time.sleep(0.3)
    assert request(web, f"/api/runs/{answering}/interrupt", {})[1] == {"interrupted": True}
    stopped = status_of(web, answering)
    assert (stopped["status"], stopped["error"]) == ("cancelled", None)
    # The session takes the next prompt as usual.
    assert status_of(web, start(web, sid, "again"))["status"] == "completed"


@pytest.mark.slow
def test_a_session_held_elsewhere_is_not_opened(web):
    from core_ai.types import Message

    sid = str(uuid.uuid4())
    store = JsonlPersistence(sessions_dir(client="web"))
    store.client = "web"
    asyncio.run(store.save_conversation(session_id=sid, messages=[Message(role="user", content="Held task")]))
    # The TUI (here, a lease in this process) holds it: the lock is per lease, not per process.
    lease = claim_session(sid, workspace=web.workspace, kind="tui")
    try:
        status, data = request(web, f"/api/sessions/{sid}/resume", {})
        assert status == 409 and "owned" in data["detail"]
        assert sid not in web.backend.sessions
        [item] = [item for item in request(web)[1] if item["session_id"] == sid]
        assert item["active"] and not item["owned"]
    finally:
        lease.release()
    status, data = request(web, f"/api/sessions/{sid}/resume", {})
    assert status == 200 and data["session_id"] == sid
    view = request(web, f"/api/sessions/{sid}")[1]
    assert view["owned"] and view["messages"][0]["content"] == "Held task" and view["running"] == ""


@pytest.mark.slow
def test_saved_web_sessions_list_and_read_without_an_agent(web):
    from core_ai.types import Message

    sid = str(uuid.uuid4())
    store = JsonlPersistence(sessions_dir(client="web"))
    store.client = "web"
    asyncio.run(store.save_conversation(session_id=sid, messages=[Message(role="user", content="Historical web task")]))
    listing = request(web)[1]
    assert any(s["session_id"] == sid and s["client"] == "web" and not s["owned"] for s in listing)
    view = request(web, f"/api/sessions/{sid}")[1]
    assert view["messages"][0]["content"] == "Historical web task"
    assert not view["owned"] and view["running"] == "" and sid not in web.backend.sessions


@pytest.mark.slow
def test_shutdown_stops_runs_and_releases_every_session(tmp_path, model, static):
    web = Web(tmp_path, static)
    sids = [open_session(web), open_session(web)]
    run = start(web, sids[0], "slow task")
    wait_for(web, run, lambda seen: any(kind == "run_started" for kind, _ in seen))
    web.close()
    assert not set(sids) & active_session_ids()
    assert not web.backend.sessions


@pytest.mark.slow
def test_client_disconnects_are_not_logged(web, capsys):
    import struct

    conn = socket.create_connection(("127.0.0.1", web.port))
    conn.sendall(b"GET /api/sessions HTTP/1.1\r\n")
    # SO_LINGER 0 makes close() send RST, like a browser dropping a socket.
    conn.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
    conn.close()
    time.sleep(0.3)
    assert "Traceback" not in capsys.readouterr().err
