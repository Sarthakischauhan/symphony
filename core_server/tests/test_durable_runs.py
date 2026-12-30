from __future__ import annotations

import asyncio
import re
import signal
import socket
import sqlite3
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Awaitable, Callable, Iterator, List, Optional

import httpx
import pytest
from core_ai.types import Message, StreamEvent
from core_server.runs.backend import RunExecutor
from core_server.runs.store import LeaseLost
from fastapi.testclient import TestClient

from core_harness import ControlPlaneEvent
from core_server import (
    DurableRunBackend,
    RunCapacityError,
    RunContext,
    RunRequest,
    RunSubmission,
    ServerConfig,
    SQLiteRunStore,
    create_app,
)

WORKER = Path(__file__).with_name("durable_worker.py")
Reply = Callable[[List[Message], int], Awaitable[List[StreamEvent]]]


class Registry:
    def __init__(self, reply: Reply) -> None:
        self.reply = reply
        self.requests: List[List[Message]] = []

    async def stream(self, model: str, messages: List[Message], tools: Any = None, **_: Any) -> Any:
        self.requests.append(list(messages))
        for event in await self.reply(messages, len(self.requests)):
            yield event


def text(value: str) -> List[StreamEvent]:
    return [StreamEvent(type="text_delta", delta=value), StreamEvent(type="done")]


def call(name: str, arguments: str = "{}") -> List[StreamEvent]:
    return [StreamEvent(type="toolcall_start", tool_call_id=name, tool_name=name),
            StreamEvent(type="toolcall_delta", delta=arguments), StreamEvent(type="done")]


def backend(path: Path, reply: Reply, tools: Any = (), **options: Any) -> DurableRunBackend:
    config = ServerConfig(registry=Registry(reply), model_id="fake:m", tools=list(tools))  # type: ignore[arg-type]
    return DurableRunBackend(RunExecutor(config), SQLiteRunStore(path / "runs.db", lease_seconds=0.6),
                             poll_seconds=0.02, **options)


def submission(message: str = "go", session: str = "s", **request: Any) -> RunSubmission:
    return RunSubmission(RunContext(session), RunRequest(message=message, **request))


async def until(server: DurableRunBackend, run_id: str, *statuses: str) -> Any:
    async with asyncio.timeout(10):
        while (run := await server.get(run_id)).status not in statuses:
            await asyncio.sleep(0.01)
    return run


async def names(server: DurableRunBackend, run_id: str, after: int = 0) -> List[str]:
    return [event.event_type async for _, event in server.events(run_id, after=after)]


def users(messages: List[Message]) -> List[str]:
    return [str(message.content) for message in messages if message.role == "user"]


@pytest.fixture
def workers(tmp_path: Path) -> Iterator[Callable[[str], tuple[subprocess.Popen[bytes], str]]]:
    started: List[subprocess.Popen[bytes]] = []

    def start(mode: str) -> tuple[subprocess.Popen[bytes], str]:
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        process = subprocess.Popen([sys.executable, str(WORKER), str(tmp_path / "runs.db"), str(tmp_path / "log"),
                                    str(port), mode])
        started.append(process)
        url = f"http://127.0.0.1:{port}"
        poll(lambda: _healthy(url))
        return process, url

    yield start
    for process in started:
        process.kill()
        process.wait()


def _healthy(url: str) -> bool:
    try:
        return httpx.get(f"{url}/health", trust_env=False).is_success
    except httpx.TransportError:
        return False


def poll(check: Callable[[], Any], seconds: float = 30) -> Any:
    deadline = time.monotonic() + seconds
    while not (found := check()):
        assert time.monotonic() < deadline, "timed out"
        time.sleep(0.05)
    return found


def test_a_killed_worker_is_replaced_and_a_webhook_sent_twice_continues_the_run_once(
        tmp_path: Path, workers: Callable[[str], tuple[subprocess.Popen[bytes], str]]) -> None:
    def done() -> List[str]:
        return (tmp_path / "log").read_text().split() if (tmp_path / "log").exists() else []

    first, url = workers("hang")
    with httpx.Client(trust_env=False, timeout=20) as client:
        run_id = client.post(f"{url}/runs", json={"message": "ship it"}).json()["run_id"]
        poll(lambda: done() == ["build", "deploy"])
        first.send_signal(signal.SIGKILL)
        first.wait()

        _, url = workers("run")
        run = f"{url}/runs/{run_id}"
        poll(lambda: client.get(run).json()["status"] == "waiting")
        assert client.get(run).json()["attempts"] == 1
        [token] = set(re.findall(r"/signals/([\w-]+)", _saved(tmp_path)))
        assert client.post(f"{url}/signals/wrong", content="{}").status_code == 404
        answers = [client.post(f"{url}/signals/{token}", json={"approved": True}).json() for _ in range(2)]
        assert answers == [{"accepted": True}, {"accepted": False}]

        stream = client.get(f"{run}/events").text
        assert client.get(run).json()["status"] == "completed"
    assert done() == ["build", "deploy", "publish"]
    assert stream.count("event: run_resumed") == 2
    assert stream.count("event: run_completed") == 1 and stream.count("event: run_waiting") == 1
    assert "may have partially run" in _saved(tmp_path)
    ordinals = [int(value) for value in re.findall(rf"id: {run_id}:(\d+)", stream)]
    assert ordinals == list(range(1, len(ordinals) + 1))


def _saved(path: Path) -> str:
    with sqlite3.connect(path / "runs.db") as db:
        return "\n".join(row[0] for row in db.execute("SELECT messages FROM conversations"))


def test_shutdown_hands_the_run_back_and_the_next_backend_continues_it(tmp_path: Path) -> None:
    async def scenario() -> None:
        started = asyncio.Event()

        async def hang(messages: List[Message], count: int) -> List[StreamEvent]:
            started.set()
            await asyncio.sleep(60)
            return []

        async def answer(messages: List[Message], count: int) -> List[StreamEvent]:
            return text("done")

        first = backend(tmp_path, hang)
        run = await first.submit(submission())
        await started.wait()
        await first.shutdown()
        assert (await first.get(run.run_id)).status == "queued"

        second = backend(tmp_path, answer)
        await second.start()
        finished = await until(second, run.run_id, "completed")
        assert finished.attempts == 0
        assert users(second.executor.config.registry.requests[0]) == ["go"]  # type: ignore[attr-defined]
        seen = await names(second, run.run_id)
        assert "run_cancelled" not in seen and seen[-1] == "run_completed" and "run_resumed" in seen
        await second.shutdown()

    asyncio.run(scenario())


def test_a_stale_worker_cannot_write(tmp_path: Path) -> None:
    store = SQLiteRunStore(tmp_path / "runs.db", lease_seconds=0.05)
    store.insert("r", submission())
    old = store.claim("a")
    assert old is not None and store.claim("b") is None
    time.sleep(0.1)
    new = store.claim("b")
    assert new is not None and new.reason == "restart" and new.run.attempts == 1
    event = ControlPlaneEvent.typed("run_completed", {})
    for write in (lambda: store.renew(old), lambda: store.append_event(old, event),
                  lambda: store.finish(old, "completed", event), lambda: store.release(old)):
        with pytest.raises(LeaseLost):
            write()
    assert store.finish(new, "completed", event) == "completed"


def test_a_transient_provider_error_is_retried_and_others_are_not(tmp_path: Path, monkeypatch: Any) -> None:
    async def scenario(error: Exception, status: str, session: str) -> Any:
        async def reply(messages: List[Message], count: int) -> List[StreamEvent]:
            if count == 1:
                raise error
            return text("done")

        server = backend(tmp_path, reply)
        run = await server.submit(submission(session=session))
        finished = await until(server, run.run_id, status)
        seen = await names(server, run.run_id)
        await server.shutdown()
        return finished, seen

    monkeypatch.setattr("core_server.runs.durable.MAX_RETRY_DELAY", 0.01)
    finished, seen = asyncio.run(scenario(httpx.ConnectError("no route"), "completed", "a"))
    assert finished.attempts == 1 and finished.error is None
    assert "run_retry_scheduled" in seen and "run_failed" not in seen
    finished, seen = asyncio.run(scenario(RuntimeError("bad request"), "failed", "b"))
    assert finished.error == "bad request" and finished.attempts == 0 and seen[-1] == "run_failed"


def test_a_run_that_keeps_stopping_its_worker_is_given_up(tmp_path: Path) -> None:
    async def scenario() -> None:
        async def reply(messages: List[Message], count: int) -> List[StreamEvent]:
            return text("done")

        server = backend(tmp_path, reply, max_attempts=2)
        server.store.lease_seconds = 0
        run = server.store.insert("r", submission())
        for _ in range(3):
            assert server.store.claim("crashing") is not None
            time.sleep(0.01)
        server.store.lease_seconds = 5
        await server.start()
        finished = await until(server, run.run_id, "failed")
        assert finished.error == "Stopped after 2 restarts or retries"
        assert server.executor.config.registry.requests == []  # type: ignore[attr-defined]
        await server.shutdown()

    asyncio.run(scenario())


def test_timers_and_scheduled_starts_survive_a_restart(tmp_path: Path) -> None:
    async def scenario() -> None:
        async def reply(messages: List[Message], count: int) -> List[StreamEvent]:
            said = users(messages)
            if "[timer finished: check]" in said[-1]:
                return text("checked")
            return text("sleeping") if messages[-1].role == "tool" else call("set_timer", '{"name":"check","seconds":0.8}')

        first = backend(tmp_path, reply)
        run = await first.submit(submission())
        later = await first.submit(submission(session="later", start_at=time.time() + 0.8))
        waiting = await until(first, run.run_id, "waiting")
        assert waiting.response().next_run_at is not None
        assert (await first.get(later.run_id)).status == "queued"
        await first.shutdown()

        second = backend(tmp_path, reply)
        await second.start()
        await until(second, run.run_id, "completed")
        assert (await names(second, run.run_id)).count("run_waiting") == 1
        await until(second, later.run_id, "waiting", "completed")
        assert (await second.get(later.run_id)).started_at >= later.ready_at
        await second.shutdown()

    asyncio.run(scenario())


def test_a_signal_can_arrive_early_time_out_or_come_too_late(tmp_path: Path) -> None:
    async def scenario() -> None:
        server: DurableRunBackend
        accepted: List[Optional[bool]] = []

        async def reply(messages: List[Message], count: int) -> List[StreamEvent]:
            said = users(messages)
            if len(said) > 1:
                return text(said[-1])
            if messages[-1].role != "tool":
                seconds = "0.2" if said == ["slow"] else "0"
                return call("wait_for_signal", f'{{"name":"ci","timeout_seconds":{seconds}}}')
            tokens[said[0]] = re.search(r"/signals/([\w-]+)", str(messages[-1].content)).group(1)  # type: ignore[union-attr]
            if said == ["early"]:
                accepted.append(await server.signal(tokens["early"], "green"))
            return text("waiting")

        tokens: dict[str, str] = {}
        server = backend(tmp_path, reply)
        early = await server.submit(submission("early", session="a"))
        slow = await server.submit(submission("slow", session="b"))
        stopped = await server.submit(submission("stopped", session="c"))
        await until(server, early.run_id, "completed")
        await until(server, slow.run_id, "completed")
        await until(server, stopped.run_id, "waiting")
        assert (await server.cancel(stopped.run_id)).status == "cancelled"
        accepted += [await server.signal(tokens["slow"], "x"), await server.signal(tokens["stopped"], "x")]
        assert accepted == [True, False, False]
        spoken = [users(request)[-1] for request in server.executor.config.registry.requests]  # type: ignore[attr-defined]
        assert any("[signal received: ci]" in line and line.endswith("green") for line in spoken)
        assert any("[no signal: ci]" in line for line in spoken)
        await server.shutdown()

    asyncio.run(scenario())


def test_one_run_per_session_and_cancel_from_another_worker(tmp_path: Path) -> None:
    async def scenario() -> None:
        started = asyncio.Event()

        async def reply(messages: List[Message], count: int) -> List[StreamEvent]:
            if users(messages)[-1] == "hang":
                started.set()
                await asyncio.sleep(60)
            return text("done")

        first, second = backend(tmp_path, reply), backend(tmp_path, reply)
        hung = await first.submit(submission("hang"))
        await started.wait()
        after = await second.submit(submission("after"))
        await asyncio.sleep(0.1)
        assert (await second.get(after.run_id)).status == "queued"
        assert (await second.cancel(hung.run_id)).status == "cancelled"
        await until(second, after.run_id, "completed")
        await asyncio.gather(first.shutdown(), second.shutdown())

    asyncio.run(scenario())


def test_capacity_and_routes(tmp_path: Path) -> None:
    async def reply(messages: List[Message], count: int) -> List[StreamEvent]:
        return text("done")

    server = backend(tmp_path, reply, max_outstanding_runs=1)
    server.store.insert("r", submission(start_at=time.time() + 60))
    with pytest.raises(RunCapacityError):
        asyncio.run(server.submit(submission()))
    config = server.executor.config
    with TestClient(create_app(config)) as client:
        assert client.post("/runs", json={"message": "x", "start_at": time.time() + 60}).status_code == 422
        assert client.post("/signals/x").status_code == 404


def test_the_store_refuses_a_file_from_a_newer_release(tmp_path: Path) -> None:
    with sqlite3.connect(tmp_path / "runs.db") as db:
        db.execute("PRAGMA user_version = 99")
    with pytest.raises(ValueError, match="version 99"):
        SQLiteRunStore(tmp_path / "runs.db")
