"""Symphony Web over core_server: HTTP policy, sessions, runs and the real in-process agents."""

import asyncio
import http.client
import json
import os
import signal
import socket
import subprocess
import sys
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
import uvicorn

from coding_agent.addons.artifacts import ArtifactStore, snapshot_path
from coding_agent.addons.persistence import active_session_ids, claim_session, sessions_dir
from coding_agent.web.assets import resolve_static
from coding_agent.web.routes import Attachment, stage_attachments
from coding_agent.web.server import create_app


@pytest.fixture
def model(monkeypatch):
    class Model(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            body = json.dumps({"data": [{"id": "web-test"}]}).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            messages = data["messages"]
            prompt = next((m["content"] for m in reversed(messages) if m["role"] == "user"), "")
            if "slow" in str(prompt):
                time.sleep(1)
            if "write" in str(prompt).lower() and messages[-1]["role"] != "tool":
                delta = {
                    "tool_calls": [
                        {
                            "index": 0,
                            "id": "write-1",
                            "type": "function",
                            "function": {
                                "name": "write_file",
                                "arguments": json.dumps(
                                    {
                                        "path": "table.csv" if "csv" in str(prompt) else "web-result.txt",
                                        "content": "a,b\n1,2\n" if "csv" in str(prompt) else "Web works\n",
                                        "activity": {"verb": "Writing", "reason": "Create the requested file."},
                                    }
                                ),
                            },
                        }
                    ]
                }
                reason = "tool_calls"
            else:
                delta, reason = {"content": "Web task completed"}, "stop"
            chunks = [
                {"choices": [{"index": 0, "delta": delta, "finish_reason": None}]},
                {"choices": [{"index": 0, "delta": {}, "finish_reason": reason}]},
            ]
            body = ("".join(f"data: {json.dumps(c)}\n\n" for c in chunks) + "data: [DONE]\n\n").encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            try:
                self.wfile.write(body)
            except BrokenPipeError:
                pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Model)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("LOCAL_BASE_URL", f"http://127.0.0.1:{server.server_port}/v1")
    monkeypatch.setenv("LOCAL_MODEL", "web-test")
    yield
    server.shutdown()
    server.server_close()


@pytest.fixture(scope="session")
def static():
    # The source checkout's web-ui is built (or reused).
    return resolve_static()


class Web:
    """A running Symphony Web app on a loopback port, as ``symphony web`` serves it."""

    def __init__(self, workspace: Path, static: Path, model: str | None = "local:web-test") -> None:
        self.workspace = workspace
        self.listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.listener.bind(("127.0.0.1", 0))
        self.listener.listen()
        self.port = self.listener.getsockname()[1]
        self.origin = f"http://127.0.0.1:{self.port}"
        self.token = "test-token-" + uuid.uuid4().hex
        self.app = create_app(workspace, model, static=static, origin=self.origin, token=self.token)
        self.backend = self.app.state.backend
        self.server = uvicorn.Server(uvicorn.Config(self.app, log_level="warning", access_log=False))
        self.thread = threading.Thread(target=self.server.run, kwargs={"sockets": [self.listener]}, daemon=True)
        self.thread.start()
        deadline = time.monotonic() + 15
        while not self.server.started:
            assert time.monotonic() < deadline, "Symphony Web did not start"
            time.sleep(0.02)

    def close(self) -> None:
        self.server.should_exit = True
        self.thread.join(timeout=15)
        self.listener.close()

    @property
    def artifact_base(self) -> str:
        return request(self, f"/api/sessions/{uuid.uuid4()}/artifacts")[1]["base"].rsplit("/", 1)[0]


@pytest.fixture
def web(tmp_path, model, static):
    server = Web(tmp_path, static)
    yield server
    server.close()


def request(web, path="/api/sessions", data=None, headers=None):
    conn = http.client.HTTPConnection("127.0.0.1", web.port, timeout=15)
    fields = {"X-Symphony-Token": web.token, "Content-Type": "application/json", **(headers or {})}
    conn.request("POST" if data is not None else "GET", path, json.dumps(data) if data is not None else None, fields)
    response = conn.getresponse()
    body = response.read()
    conn.close()
    if response.headers.get("Content-Type") == "application/json":
        return response.status, json.loads(body)
    return response.status, body


def open_session(web, **body):
    status, data = request(web, "/api/sessions", body)
    assert status == 200, data
    return data["session_id"]


def start(web, sid, message, **fields):
    status, data = request(web, "/api/runs", {"message": message, "session_id": sid, **fields})
    assert status == 202, data
    return data["run_id"]


def events(web, run, last_event_id=None):
    """Read a run's SSE stream to its end: (id, event type, payload) per event."""
    headers = {"X-Symphony-Token": web.token}
    if last_event_id:
        headers["Last-Event-ID"] = last_event_id
    conn = http.client.HTTPConnection("127.0.0.1", web.port, timeout=30)
    conn.request("GET", f"/api/runs/{run}/events", headers=headers)
    response = conn.getresponse()
    assert response.status == 200
    found, block = [], {}
    for raw in response:
        line = raw.decode().rstrip("\n")
        if not line:
            if "data" in block:
                data = json.loads(block["data"])
                found.append((block.get("id", ""), data["event_type"], data["payload"]))
            block = {}
            continue
        name, _, value = line.partition(": ")
        block[name] = value
    conn.close()
    return found


def wait_for(web, run, predicate, timeout=15):
    """Read the run's events as they arrive until ``predicate`` holds for them."""
    deadline = time.monotonic() + timeout
    seen: list = []
    conn = http.client.HTTPConnection("127.0.0.1", web.port, timeout=timeout)
    conn.request("GET", f"/api/runs/{run}/events", headers={"X-Symphony-Token": web.token})
    response = conn.getresponse()
    block: dict = {}
    try:
        while time.monotonic() < deadline:
            raw = response.readline()
            if not raw:
                break
            line = raw.decode().rstrip("\n")
            if line:
                name, _, value = line.partition(": ")
                block[name] = value
                continue
            if "data" in block:
                data = json.loads(block["data"])
                seen.append((data["event_type"], data["payload"]))
                if predicate(seen):
                    return seen
            block = {}
    finally:
        conn.close()
    raise AssertionError(f"condition not met; events: {[kind for kind, _ in seen]}")


def status_of(web, run, timeout=15):
    """The run's state once it has finished."""
    deadline = time.monotonic() + timeout
    while True:
        state = request(web, f"/api/runs/{run}")[1]
        if state["status"] in {"completed", "failed", "cancelled"}:
            return state
        assert time.monotonic() < deadline, state
        time.sleep(0.05)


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
    # A refresh gets the baseline and every run since, to replay in order.
    view = request(web, f"/api/sessions/{sid}")[1]
    assert view["owned"] and view["runs"] == [run] and view["model"] == "local:web-test"
    assert events(web, run, last_event_id=f"{run}:1")[0][0] == f"{run}:2"
    # The agent saved the turn in the web client's store.
    listing = request(web)[1]
    [item] = [item for item in listing if item["session_id"] == sid]
    assert item["owned"] and item["active"] and item["client"] == "web"
    second = start(web, sid, "Continue")
    assert status_of(web, second)["status"] == "completed"
    assert request(web, f"/api/sessions/{sid}")[1]["runs"] == [run, second]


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
    minimal = start(web, sid, "hi", reasoning_effort="minimal")
    state = status_of(web, minimal)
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
    # The session takes the next prompt as usual.
    assert status_of(web, start(web, sid, "again"))["status"] == "completed"


@pytest.mark.slow
def test_a_session_held_elsewhere_is_not_opened(web):
    from coding_agent.addons.persistence import JsonlPersistence
    from core_ai.types import Message

    sid = str(uuid.uuid4())
    store = JsonlPersistence(sessions_dir(web.workspace, client="web"))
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
    assert view["owned"] and view["messages"][0]["content"] == "Held task" and view["runs"] == []


@pytest.mark.slow
def test_saved_web_sessions_list_and_read_without_an_agent(web):
    from coding_agent.addons.persistence import JsonlPersistence
    from core_ai.types import Message

    sid = str(uuid.uuid4())
    store = JsonlPersistence(sessions_dir(web.workspace, client="web"))
    store.client = "web"
    asyncio.run(store.save_conversation(session_id=sid, messages=[Message(role="user", content="Historical web task")]))
    listing = request(web)[1]
    assert any(s["session_id"] == sid and s["client"] == "web" and not s["owned"] for s in listing)
    view = request(web, f"/api/sessions/{sid}")[1]
    assert view["messages"][0]["content"] == "Historical web task"
    assert not view["owned"] and view["runs"] == [] and sid not in web.backend.sessions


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


@pytest.mark.slow
def test_browser_refresh_streaming_and_approval(web):
    """Run with the CI-installed Chromium or the system browser."""
    import shutil

    from playwright.sync_api import expect, sync_playwright

    with sync_playwright() as playwright:
        chromium = shutil.which("chromium") or shutil.which("chromium-browser")
        if chromium is None:
            chrome = Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
            chromium = str(chrome) if chrome.is_file() else None
        if chromium is None:
            pytest.skip("chromium or Google Chrome is required for the browser test")
        browser = playwright.chromium.launch(executable_path=chromium, chromium_sandbox=True)
        page = browser.new_page()
        failures = []
        page.on("pageerror", lambda error: failures.append(str(error)))
        page.goto(f"{web.origin}/#{web.token}")
        # SDK layout tokens must not stack the main panel below the sidebar.
        sidebar_box = page.locator('[data-slot="sidebar-container"]').bounding_box()
        main_box = page.locator("main").bounding_box()
        assert sidebar_box and main_box
        assert main_box["y"] == sidebar_box["y"] == 0
        assert main_box["x"] >= sidebar_box["x"] + sidebar_box["width"] - 1
        (web.workspace / "web-result.txt").write_text("Original content\n")
        # The chat SDK composer starts a session with its first prompt.
        page.get_by_label("Coding task").fill("write a file")
        page.get_by_role("button", name="Send message", exact=True).click()
        # A live session shows its model in the header and no reconnecting badge.
        expect(page.locator(".topbar .model")).to_have_attribute("title", "local:web-test")
        expect(page.get_by_text("reconnecting…", exact=True)).to_have_count(0)
        # Overwriting the pre-existing file asks for confirmation when the
        # approval policy does; answer it with the card's first choice.
        card = page.get_by_role("region", name="Approval required")
        reply = page.get_by_text("Web task completed", exact=True)
        expect(card.or_(reply).first).to_be_visible(timeout=15000)
        if card.is_visible():
            card.get_by_role("button").first.click()
        expect(reply).to_be_visible(timeout=15000)
        assert (web.workspace / "web-result.txt").read_text() == "Web works\n"
        # A refresh replays the held session's runs from core_server.
        page.reload()
        expect(page.get_by_text("Web task completed", exact=True)).to_have_count(1)
        expect(page.locator(".topbar .model")).to_have_attribute("title", "local:web-test")
        expect(page.get_by_text("reconnecting…", exact=True)).to_have_count(0)
        page.get_by_label("Coding task").fill("second turn")
        page.get_by_role("button", name="Send message", exact=True).click()
        expect(page.get_by_text("Web task completed", exact=True)).to_have_count(2, timeout=15000)
        expect(page.get_by_role("button", name="Send message", exact=True)).to_be_visible()
        page.get_by_role("button", name="Refresh sessions", exact=True).click()
        search = page.get_by_label("Search sessions")
        search.fill("no matching session")
        expect(page.get_by_text("No matching sessions", exact=True)).to_be_visible()
        page.get_by_role("button", name="Clear search", exact=True).click()
        page.get_by_role("button", name="Pin write a file", exact=True).click()
        expect(page.get_by_role("region", name="Pinned")).to_be_visible()
        page.set_viewport_size({"width": 390, "height": 844})
        menu = page.get_by_role("button", name="Open session navigation", exact=True)
        menu.click()
        drawer = page.get_by_role("dialog")
        expect(drawer.get_by_label("Search sessions")).to_be_visible()
        page.keyboard.press("Escape")
        expect(drawer).to_have_count(0)
        expect(menu).to_be_focused()
        assert not failures
        browser.close()


def test_cli_web_dispatch(monkeypatch):
    from coding_agent.cli import main

    calls = []
    monkeypatch.setattr(sys, "argv", ["symphony", "web", "--no-browser"])
    monkeypatch.setattr("coding_agent.web.server.main", lambda args: calls.append(args) or 0)
    with pytest.raises(SystemExit) as exit:
        main()
    assert exit.value.code == 0 and calls == [["--no-browser"]]


def test_persistence_honors_configured_symphony_home(tmp_path, monkeypatch):
    from coding_agent.addons.persistence import active_dir

    monkeypatch.setenv("SYMPHONY_HOME", str(tmp_path / "custom"))
    assert sessions_dir(client="tui") == tmp_path / "custom" / "tui" / "sessions"
    assert active_dir() == tmp_path / "custom" / "active"


def test_cli_opens_browser(monkeypatch, tmp_path, model, static):
    from types import SimpleNamespace

    from coding_agent.web import server

    opened = []
    monkeypatch.setattr(server.webbrowser, "open", opened.append)
    monkeypatch.setattr(
        server.threading, "Timer", lambda delay, callback, args: SimpleNamespace(start=lambda: callback(*args), cancel=lambda: None)
    )
    monkeypatch.setattr(server.uvicorn.Server, "run", lambda self, sockets=None: None)
    monkeypatch.setattr(server, "resolve_static", lambda: static)
    assert server.main(["--workspace", str(tmp_path)]) == 0
    assert len(opened) == 1 and opened[0].startswith("http://127.0.0.1:")
    assert len(opened[0].split("#")[1]) >= 32


def test_cli_reports_a_missing_frontend(monkeypatch, tmp_path, capsys):
    from coding_agent.web import server
    from coding_agent.web.assets import AssetsError

    def missing():
        raise AssetsError("no frontend")

    monkeypatch.setattr(server, "resolve_static", missing)
    assert server.main(["--workspace", str(tmp_path)]) == 1
    assert "symphony web: error: no frontend" in capsys.readouterr().err


def test_packaged_frontend_wins_over_the_source_checkout(tmp_path):
    packaged, source = tmp_path / "dist", tmp_path / "web-ui"
    (source / "dist").mkdir(parents=True)
    (source / "package.json").write_text("{}")
    (source / "dist" / "index.html").write_text("source")
    assert resolve_static(packaged, source) == source / "dist"
    packaged.mkdir()
    (packaged / "index.html").write_text("wheel")
    assert resolve_static(packaged, source) == packaged
    from coding_agent.web.assets import AssetsError

    with pytest.raises(AssetsError, match="reinstall symphony-code"):
        resolve_static(tmp_path / "none", tmp_path / "nothing")


@pytest.mark.slow
@pytest.mark.skipif(os.name == "nt", reason="POSIX terminal process-group signals")
@pytest.mark.parametrize("signum", [signal.SIGINT, signal.SIGTERM])
def test_cli_shutdown_closes_sessions_without_tracebacks(tmp_path, model, signum):
    # Run the actual CLI with a held session, then simulate Ctrl-C (the whole
    # terminal group) or a process manager's SIGTERM.
    process = subprocess.Popen(
        [sys.executable, "-m", "coding_agent.cli", "web", "--no-browser", "--workspace", str(tmp_path),
         "--model", "local:web-test"],
        start_new_session=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )
    try:
        found: dict[str, str] = {}

        def read_startup():
            for line in process.stdout:
                if line.startswith("Open "):
                    found["url"] = line.split()[1]
                    return

        reader = threading.Thread(target=read_startup, daemon=True)
        reader.start()
        reader.join(timeout=30)
        assert "url" in found, "symphony web did not start"
        origin, token = found["url"].split("/#")
        conn = http.client.HTTPConnection(origin.removeprefix("http://"), timeout=30)
        conn.request("POST", "/api/sessions", "{}", {"X-Symphony-Token": token, "Content-Type": "application/json"})
        response = conn.getresponse()
        assert response.status == 200, response.read()
        sid = json.loads(response.read())["session_id"]
        conn.close()
        assert sid in active_session_ids()
        if signum == signal.SIGINT:
            os.killpg(process.pid, signum)
        else:
            process.send_signal(signum)
        stdout, stderr = process.communicate(timeout=30)
        assert process.returncode == 0, stderr
        assert stdout.splitlines().count("Goodbye!") == 1
        assert "Traceback" not in stderr
        assert sid not in active_session_ids()
    finally:
        if process.poll() is None:
            process.kill()
            process.communicate(timeout=10)


PNG = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=="


def test_stage_attachments_validates_and_writes_images(tmp_path):
    [path] = stage_attachments([Attachment(media_type="image/png", data_url=f"data:image/png;base64,{PNG}")], tmp_path)
    assert path.endswith(".png") and open(path, "rb").read().startswith(b"\x89PNG")
    for bad in (
        [Attachment(media_type="text/plain", data_url="data:text/plain;base64,aGk=")],
        [Attachment(media_type="image/png", data_url="data:image/jpeg;base64,aGk=")],
        [Attachment(media_type="image/png", data_url="data:image/png;base64,***")],
    ):
        with pytest.raises(ValueError):
            stage_attachments(bad, tmp_path)
    assert len(list(tmp_path.iterdir())) == 1


@pytest.mark.slow
def test_prompt_images_reach_the_agent_as_staged_files(web):
    sid = open_session(web)
    bad = {"message": "look", "attachments": [{"media_type": "image/svg+xml", "data_url": "data:,"}]}
    assert request(web, f"/api/sessions/{sid}/runs", bad)[0] == 400
    image = {"media_type": "image/png", "data_url": f"data:image/png;base64,{PNG}", "filename": "a.png"}
    assert request(web, f"/api/sessions/{sid}/runs", {"message": "look", "attachments": [image] * 9})[0] == 422
    assert request(web, f"/api/sessions/{uuid.uuid4()}/runs", {"message": "look", "attachments": [image]})[0] == 409
    status, accepted = request(web, f"/api/sessions/{sid}/runs", {"message": "look", "attachments": [image]})
    assert status == 202, accepted
    assert accepted["events_url"] == f"/api/runs/{accepted['run_id']}/events"
    assert status_of(web, accepted["run_id"])["status"] == "completed"
    assert request(web, f"/api/sessions/{sid}")[1]["runs"] == [accepted["run_id"]]
    # A slash command takes no images.
    status, accepted = request(web, f"/api/sessions/{sid}/runs", {"message": "/status", "attachments": [image]})
    state = status_of(web, accepted["run_id"])
    assert state["status"] == "failed" and "image attachments" in state["error"]


def artifact_request(web, path, headers=None):
    conn = http.client.HTTPConnection("127.0.0.1", web.port, timeout=10)
    conn.request("GET", path, headers=headers or {})
    response = conn.getresponse()
    body = response.read()
    conn.close()
    return response.status, response.headers, body


@pytest.mark.slow
def test_artifact_files_are_sandboxed_and_cannot_traverse(web):
    tmp_path = web.workspace
    site = tmp_path / "site"
    site.mkdir()
    (site / "index.html").write_text("<script>document.title='x'</script>")
    (site / "app.css").write_text("body{}")
    sid = str(uuid.uuid4())
    saved = ArtifactStore(sessions_dir(tmp_path, client="web")).save(sid, snapshot_path(site, tmp_path), "c1")
    assert saved is not None
    root = web.artifact_base
    base = f"{root}/{sid}/{saved.manifest.id}"

    status, headers, body = artifact_request(web, f"{base}/v1/index.html", {"Sec-Fetch-Site": "cross-site"})
    assert status == 200 and body.startswith(b"<script>")
    assert headers["Content-Type"].startswith("text/html")
    policy = headers["Content-Security-Policy"]
    assert policy.startswith("sandbox allow-scripts;") and "allow-same-origin" not in policy
    assert f"frame-ancestors {web.origin}" in policy and "connect-src 'none'" in policy
    assert artifact_request(web, f"{base}/v1/app.css")[1]["Content-Type"].startswith("text/css")

    (tmp_path / "secret.txt").write_text("secret")
    for path in [
        f"{base}/v1/../../../../../secret.txt",
        f"{base}/v1/%2e%2e/%2e%2e/manifest.json/../../x",
        f"{base}/v1",
        f"{root}/{sid}/..%2f..%2f/v1/index.html",
    ]:
        assert artifact_request(web, path)[0] in {400, 403, 404, 422}, path
    assert artifact_request(web, f"/artifacts/{web.token}/{sid}/{saved.manifest.id}/v1/index.html")[0] == 403
    assert artifact_request(web, f"{base}/v1/index.html", {"Host": "evil.example"})[0] == 403
    assert artifact_request(web, f"{root}/not-a-uuid/x/v1/a")[0] == 422


@pytest.mark.slow
def test_session_artifacts_come_from_the_run(web):
    sid = open_session(web)
    run = start(web, sid, "write a csv")
    assert status_of(web, run)["status"] == "completed"
    assert "artifact_created" in [kind for _, kind, _ in events(web, run)]
    status, listed = request(web, f"/api/sessions/{sid}/artifacts")
    assert status == 200 and listed["base"] == f"{web.artifact_base}/{sid}"
    [artifact] = listed["artifacts"]
    assert (artifact["kind"], artifact["title"], artifact["entry"]) == ("csv", "table.csv", "v1/table.csv")
    status, _, body = artifact_request(web, f"{listed['base']}/{artifact['id']}/{artifact['entry']}")
    assert status == 200 and body == b"a,b\n1,2\n"
    assert request(web, f"/api/sessions/{sid}/artifacts", headers={"X-Symphony-Token": "bad"})[0] == 403
