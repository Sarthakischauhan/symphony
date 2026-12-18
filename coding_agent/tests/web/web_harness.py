"""A running Symphony Web for the web tests: a stub model, the app on a loopback port, and HTTP/SSE helpers."""

import http.client
import json
import socket
import threading
import time
import uuid
from pathlib import Path

import uvicorn
from coding_agent.web.server import SHUTDOWN_GRACE_SECONDS, Server, create_app

# A 1x1 PNG.
PNG = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=="


class Web:
    """A running Symphony Web app on a loopback port, as ``symphony web`` serves it."""

    def __init__(self, workspace: Path, static: Path, model: str | None = "local:web-test", **options) -> None:
        self.workspace = workspace
        self.listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.listener.bind(("127.0.0.1", 0))
        self.listener.listen()
        self.port = self.listener.getsockname()[1]
        self.origin = f"http://127.0.0.1:{self.port}"
        self.token = "test-token-" + uuid.uuid4().hex
        self.app = create_app(
            workspace, model, **{"static": static, "origin": self.origin, "token": self.token, **options}
        )
        self.backend = self.app.state.backend
        self.server = Server(
            uvicorn.Config(
                self.app,
                log_level="warning",
                access_log=False,
                timeout_graceful_shutdown=SHUTDOWN_GRACE_SECONDS,
            ),
            backend=self.backend,
        )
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


def follow(web, path, predicate, *, timeout=15, headers=None):
    """Read an SSE stream as it arrives until ``predicate`` holds: (id, event type, payload) per event."""
    deadline = time.monotonic() + timeout
    seen: list = []
    conn = http.client.HTTPConnection("127.0.0.1", web.port, timeout=timeout)
    conn.request("GET", path, headers={"X-Symphony-Token": web.token, **(headers or {})})
    response = conn.getresponse()
    assert response.status == 200, response.read()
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
                seen.append((block.get("id", ""), data["event_type"], data["payload"]))
                if predicate(seen):
                    return seen
            block = {}
    finally:
        conn.close()
    raise AssertionError(f"condition not met; events: {[kind for _, kind, _ in seen]}")


def wait_for(web, run, predicate, timeout=15):
    """Read the run's events as they arrive until ``predicate`` holds for their (type, payload) pairs."""
    found = follow(
        web, f"/api/runs/{run}/events", lambda seen: predicate([(kind, body) for _, kind, body in seen]), timeout=timeout
    )
    return [(kind, body) for _, kind, body in found]


def session_cursor(web, sid, after=0):
    """The SSE id ``<session>:<hold>:<n>`` for a position in this hold."""
    if isinstance(after, str) and after.count(":") == 2:
        return after
    return web.backend.sessions[sid].sink.stream.event_id(int(after))


def session_events(web, sid, predicate, *, after=0, timeout=15, headers=None):
    """A held session's stream from ``after`` until ``predicate`` holds: (number, event type, payload) per event."""
    found = follow(web, f"/api/sessions/{sid}/events?after={session_cursor(web, sid, after)}", predicate, timeout=timeout, headers=headers)
    return [(int(event_id.rsplit(":", 1)[1]), kind, body) for event_id, kind, body in found]


def ended(run):
    """A ``session_events`` predicate: the run's ``done`` has arrived."""
    return lambda seen: any(kind == "done" and body["run_id"] == run for _, kind, body in seen)


def status_of(web, run, timeout=15):
    """The run's state once it has finished."""
    deadline = time.monotonic() + timeout
    while True:
        state = request(web, f"/api/runs/{run}")[1]
        if state["status"] in {"completed", "failed", "cancelled"}:
            return state
        assert time.monotonic() < deadline, state
        time.sleep(0.05)
