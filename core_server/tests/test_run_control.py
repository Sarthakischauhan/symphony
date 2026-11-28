"""Answer and interrupt routes for a RunControl backend (no live API)."""

from __future__ import annotations

import json
import socket
import threading
import time
from contextlib import contextmanager
from typing import Any, Iterator

import httpx
import uvicorn
from core_harness import Addon, Tool
from fastapi.testclient import TestClient

from core_server import InProcessRunBackend, RunControl, RunExecutor, ServerConfig, create_app
from test_server import BlockingRegistry, FakeRegistry, echo


class AskAddon(Addon):
    """Asks before every tool and allows it only on "yes"."""

    name = "ask"

    async def before_tool(self, **payload: Any) -> str | None:
        answer = await payload["sink"].interaction.request_user_input(
            question=f"Run {payload['tool_name']}?",
            choices=["yes", "no"],
            default="no",
            kind="approval",
            emit=payload["emit"],
        )
        return None if answer == "yes" else "tool call denied by user"


def _ask_app() -> Any:
    return create_app(
        ServerConfig(
            registry=FakeRegistry(),
            model_id="openai:test",
            tools=[Tool(echo)],
            addon_factories=[lambda _: AskAddon()],
        )
    )


def _read_until(lines: Any, event_type: str) -> dict[str, Any]:
    current = ""
    for line in lines:
        if line.startswith("event: "):
            current = line[len("event: "):]
        elif line.startswith("data: ") and current == event_type:
            return json.loads(line[len("data: "):])["payload"]
    raise AssertionError(f"stream ended before {event_type}")


@contextmanager
def serve(app: Any) -> Iterator[str]:
    """Run the app on a real loopback port; TestClient buffers whole SSE bodies."""
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    try:
        for _ in range(50):
            if server.started:
                break
            time.sleep(0.05)
        assert server.started
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        thread.join(timeout=5)


def test_answer_route_resolves_the_runs_open_question() -> None:
    with serve(_ask_app()) as base, httpx.Client(base_url=base, timeout=5.0) as client:
        run = client.post("/runs", json={"message": "echo pong"}).json()
        with client.stream("GET", run["events_url"]) as response:
            lines = response.iter_lines()
            question = _read_until(lines, "question_asked")
            assert question["question"] == "Run echo?"
            wrong = client.post(
                f"/runs/{run['run_id']}/answer",
                json={"request_id": "not-open", "value": "yes"},
            )
            assert wrong.status_code == 409
            answered = client.post(
                f"/runs/{run['run_id']}/answer",
                json={"request_id": question["request_id"], "value": "yes"},
            )
            assert answered.status_code == 204
            completed = _read_until(lines, "tool_execution_completed")
            assert completed["tool_name"] == "echo"
            assert not completed.get("error")
            _read_until(lines, "run_completed")
        assert client.get(f"/runs/{run['run_id']}").json()["status"] == "completed"
        again = client.post(
            f"/runs/{run['run_id']}/answer",
            json={"request_id": question["request_id"], "value": "yes"},
        )
        assert again.status_code == 409
        unknown_run = client.post(
            "/runs/missing/answer",
            json={"request_id": question["request_id"], "value": "yes"},
        )
        assert unknown_run.status_code == 404


def test_interrupt_route_stops_the_active_turn() -> None:
    registry = BlockingRegistry()
    app = create_app(ServerConfig(registry=registry, model_id="openai:test"))
    with serve(app) as base, httpx.Client(base_url=base, timeout=5.0) as client:
        run = client.post("/runs", json={"message": "wait"}).json()
        with client.stream("GET", run["events_url"]) as response:
            lines = response.iter_lines()
            _read_until(lines, "run_started")
            assert registry.started.wait(timeout=2)
            interrupted = client.post(f"/runs/{run['run_id']}/interrupt")
            assert interrupted.status_code == 200
            assert interrupted.json() == {"interrupted": True}
            _read_until(lines, "run_cancelled")
        assert registry.closed.wait(timeout=3)
        assert client.get(f"/runs/{run['run_id']}").json()["status"] == "cancelled"
        idle = client.post(f"/runs/{run['run_id']}/interrupt")
        assert idle.json() == {"interrupted": False}
        assert client.post("/runs/missing/interrupt").status_code == 404


class RoutesOnlyBackend:
    """A RunBackend that is not a RunControl, like an application's durable backend."""

    def __init__(self, inner: InProcessRunBackend) -> None:
        self.inner = inner

    async def submit(self, submission: Any) -> Any:
        return await self.inner.submit(submission)

    async def get(self, run_id: str) -> Any:
        return await self.inner.get(run_id)

    async def events(self, run_id: str, *, after: int = 0) -> Any:
        async for item in self.inner.events(run_id, after=after):
            yield item

    async def cancel(self, run_id: str) -> Any:
        return await self.inner.cancel(run_id)

    async def shutdown(self) -> None:
        await self.inner.shutdown()


def test_answer_and_interrupt_routes_exist_only_for_a_run_control_backend() -> None:
    config = ServerConfig(registry=FakeRegistry(), model_id="openai:test")
    backend = RoutesOnlyBackend(InProcessRunBackend(RunExecutor(config)))
    assert not isinstance(backend, RunControl)
    assert isinstance(backend.inner, RunControl)
    app = create_app(config, run_backend=backend)
    paths = app.openapi()["paths"]
    assert "/runs/{run_id}/cancel" in paths
    assert "/runs/{run_id}/answer" not in paths
    assert "/runs/{run_id}/interrupt" not in paths
    full = create_app(config).openapi()["paths"]
    assert "/runs/{run_id}/answer" in full
    assert "/runs/{run_id}/interrupt" in full


def test_interrupting_a_queued_run_cancels_it() -> None:
    registry = BlockingRegistry()
    app = create_app(ServerConfig(registry=registry, model_id="openai:test"))
    with TestClient(app) as client:
        first = client.post("/runs", json={"message": "wait", "session_id": "shared"}).json()
        assert registry.started.wait(timeout=2)
        queued = client.post("/runs", json={"message": "next", "session_id": "shared"}).json()
        assert client.get(f"/runs/{queued['run_id']}").json()["status"] == "queued"
        interrupted = client.post(f"/runs/{queued['run_id']}/interrupt")
        assert interrupted.json() == {"interrupted": True}
        assert client.get(f"/runs/{queued['run_id']}").json()["status"] == "cancelled"
        assert client.get(f"/runs/{first['run_id']}").json()["status"] == "running"
        assert client.post(f"/runs/{first['run_id']}/interrupt").json() == {"interrupted": True}
