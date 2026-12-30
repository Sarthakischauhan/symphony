"""Listening for MCP events: push, poll, resuming, gaps, refusals and lost connections."""

from __future__ import annotations

import asyncio
import contextlib
import sys
from pathlib import Path
from typing import Any, AsyncIterator, Optional

import pytest
from core_harness.mcp_client import events as mcp_events
from core_harness.mcp_client.config import McpConfig
from core_harness.mcp_client.events import Batch, EventsUnsupported, SubscriptionEnded
from core_harness.mcp_client.manager import McpConnection, McpManager
from mcp_events_fixture import EventServer, HttpFixture, Refused

HARBOR = {"repository": "acme/harbor"}


@pytest.fixture(autouse=True)
def _quick(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mcp_events, "RETRY_SECONDS", (0.05, 0.2))
    monkeypatch.setattr(mcp_events, "POLL_FLOOR_SECONDS", 0.02)


@contextlib.asynccontextmanager
async def connected(tmp_path: Path, server: dict[str, Any]) -> AsyncIterator[McpConnection]:
    config = McpConfig.model_validate({"servers": {"bridge": server}})
    manager = McpManager(config, workspace=tmp_path, logs=tmp_path / "logs", auth_root=tmp_path / "auth")
    try:
        yield await manager.ready("bridge")
    finally:
        await manager.aclose()


async def until(watch: AsyncIterator[Batch], count: int, seen: Optional[list[Batch]] = None) -> tuple[list[str], Batch]:
    ids: list[str] = []
    async with asyncio.timeout(10):
        async for batch in watch:
            if seen is not None:
                seen.append(batch)
            ids += [event.event_id for event in batch.events]
            if len(ids) >= count:
                return ids, batch
    raise AssertionError("the watch ended by itself")


async def listening(watch: AsyncIterator[Batch]) -> Batch:
    async with asyncio.timeout(10):
        while True:
            batch = await anext(watch)
            if not batch.problem:
                return batch


@pytest.mark.parametrize("delivery", [("push",), ("poll",)])
def test_events_arrive_in_order_and_resume_from_the_cursor(tmp_path: Path, delivery: tuple[str, ...]) -> None:
    server = EventServer(delivery=delivery)

    async def run() -> None:
        async with connected(tmp_path, {"url": http.url}) as connection:
            assert connection.supports_events and connection.status.summary()["events"]
            assert connection.status.server_name == "events-fixture"
            watch = connection.watch("issue.created", HARBOR)
            first = await listening(watch)
            assert first.events == () and not first.truncated
            for number in range(20):
                server.emit(f"e{number}", title=f"Bug {number}")
            server.emit("other", repository="acme/lantern")
            ids, last = await until(watch, 20)
            assert ids == [f"e{number}" for number in range(20)]
            await watch.aclose()
        server.emit("while-away")
        async with connected(tmp_path, {"url": http.url}) as connection:
            watch = connection.watch("issue.created", HARBOR, last.cursor, max_age_ms=60_000)
            ids, _ = await until(watch, 1)
            assert ids == ["while-away"]
            await watch.aclose()

    with HttpFixture(server) as http:
        asyncio.run(run())
    method = "events/stream" if delivery == ("push",) else "events/poll"
    assert server.sent(method)[-1]["maxAgeMs"] == 60_000
    headers = [sent for name, _, sent in server.requests if name == method]
    assert {sent["mcp-param-repository"] for sent in headers} == {"acme/harbor"}
    assert {sent["mcp-name"] for sent in headers} == {"issue.created"}


def test_a_quiet_stream_moves_the_cursor_and_two_streams_stay_apart(tmp_path: Path) -> None:
    server = EventServer(delivery=("push",), heartbeat_ms=50)

    async def run() -> None:
        async with connected(tmp_path, {"url": http.url}) as connection:
            harbor = connection.watch("issue.created", HARBOR)
            lantern = connection.watch("issue.created", {"repository": "acme/lantern"})
            await asyncio.gather(listening(harbor), listening(lantern))
            server.emit("h", repository="acme/harbor")
            server.emit("l", repository="acme/lantern")
            (first, _), (second, _) = await asyncio.gather(until(harbor, 1), until(lantern, 1))
            assert (first, second) == (["h"], ["l"])
            async with asyncio.timeout(5):
                while (await anext(harbor)).cursor != "2":
                    pass
            await harbor.aclose()
            await lantern.aclose()
            async with asyncio.timeout(5):
                while server.streams:
                    await asyncio.sleep(0.02)

    with HttpFixture(server) as http:
        asyncio.run(run())


@pytest.mark.parametrize("break_it", ["cut", "silence"])
def test_a_lost_stream_is_opened_again_without_losing_events(tmp_path: Path, break_it: str) -> None:
    server = EventServer(delivery=("push",), heartbeat_ms=60)

    async def run() -> None:
        async with connected(tmp_path, {"url": http.url}) as connection:
            watch = connection.watch("issue.created", HARBOR)
            await listening(watch)
            server.emit("before")
            assert (await until(watch, 1))[0] == ["before"]
            getattr(server, break_it)()
            server.emit("during")
            ids, _ = await until(watch, 1)
            assert ids == ["during"]
            await watch.aclose()

    with HttpFixture(server) as http:
        asyncio.run(run())


def test_an_unreachable_server_is_reported_and_followed_again(tmp_path: Path) -> None:
    server = EventServer(delivery=("poll",))
    http = HttpFixture(server)

    async def run() -> None:
        async with connected(tmp_path, {"url": http.url}) as connection:
            watch = connection.watch("issue.created", HARBOR)
            await listening(watch)
            http.close()
            async with asyncio.timeout(10):
                while not (batch := await anext(watch)).problem:
                    pass
            assert batch.problem.startswith("bridge ") and batch.cursor == "0"
            server.emit("while-down")
            with HttpFixture(server, http.port):
                ids, _ = await until(watch, 1)
            assert ids == ["while-down"]
            await watch.aclose()

    asyncio.run(run())


def test_missed_and_refused_cursors_say_there_is_a_gap(tmp_path: Path) -> None:
    server = EventServer(delivery=("push", "poll"))

    async def run() -> None:
        async with connected(tmp_path, {"url": http.url}) as connection:
            server.emit("old")
            server.forget()
            watch = connection.watch("issue.created", HARBOR, "0")
            assert (await listening(watch)).truncated
            await watch.aclose()
            watch = connection.watch("issue.created", HARBOR, "from another server")
            assert (await listening(watch)).truncated
            assert not (await listening(watch)).truncated
            await watch.aclose()

    with HttpFixture(server) as http:
        asyncio.run(run())


def test_a_backlog_is_read_page_by_page(tmp_path: Path) -> None:
    server = EventServer(delivery=("poll",), page=3, poll_ms=60_000)

    async def run() -> None:
        async with connected(tmp_path, {"url": http.url}) as connection:
            for number in range(10):
                server.emit(f"e{number}")
            watch = connection.watch("issue.created", HARBOR, "0")
            assert (await until(watch, 10))[0] == [f"e{number}" for number in range(10)]
            await watch.aclose()

    with HttpFixture(server) as http:
        asyncio.run(run())


def test_what_can_never_work_is_refused_in_plain_words(tmp_path: Path) -> None:
    server = EventServer()

    async def refused(connection: McpConnection, name: str, arguments: dict[str, Any]) -> str:
        with pytest.raises(EventsUnsupported) as refusal:
            async with asyncio.timeout(10):
                await anext(connection.watch(name, arguments))
        return str(refusal.value)

    async def run() -> None:
        async with connected(tmp_path, {"url": http.url}) as connection:
            assert "no event called push" in await refused(connection, "push", {})
            assert "'repository' is a required property" in await refused(connection, "issue.created", {})
            assert "label: 'nope' is not one of" in await refused(
                connection, "issue.created", {**HARBOR, "label": "nope"})
            assert not server.sent("events/stream") and not server.sent("events/poll")
            server.refusal = Refused(-32024, "Forbidden")
            assert "doesn't allow this account" in await refused(connection, "issue.created", HARBOR)
            server.types[0]["delivery"] = ["webhook"]
            await connection.event_types(refresh=True)
            assert "public web address" in await refused(connection, "issue.created", HARBOR)
        server.advertises = False
        async with connected(tmp_path, {"url": http.url}) as connection:
            assert not connection.supports_events
            assert await refused(connection, "issue.created", HARBOR) == "bridge doesn't send events."

    with HttpFixture(server) as http:
        asyncio.run(run())


def test_a_withdrawn_subscription_ends(tmp_path: Path) -> None:
    server = EventServer(delivery=("push",))

    async def run() -> None:
        async with connected(tmp_path, {"url": http.url}) as connection:
            watch = connection.watch("issue.created", HARBOR)
            await listening(watch)
            server.terminate(-32026, "Unsupported", feature="payloadSchema", reason="schema_changed")
            await asyncio.sleep(0.1)
            async with asyncio.timeout(10):
                while len(server.sent("events/stream")) < 2:
                    await anext(watch)
            await listening(watch)
            server.terminate(-32024, "Forbidden", reason="Access revoked")
            with pytest.raises(SubscriptionEnded, match="doesn't allow this account"):
                await until(watch, 1)

    with HttpFixture(server) as http:
        asyncio.run(run())


def test_an_event_without_replay_starts_from_now(tmp_path: Path) -> None:
    server = EventServer(delivery=("push",), replay=False)

    async def run() -> None:
        async with connected(tmp_path, {"url": http.url}) as connection:
            server.emit("before")
            watch = connection.watch("issue.created", HARBOR)
            assert (await listening(watch)).cursor is None
            server.emit("after")
            ids, last = await until(watch, 1)
            assert (ids, last.cursor) == (["after"], None)
            await watch.aclose()

    with HttpFixture(server) as http:
        asyncio.run(run())


def test_a_stdio_server_pushes_and_is_started_again_when_it_dies(tmp_path: Path) -> None:
    fixture = {"command": sys.executable, "args": [str(Path(__file__).with_name("mcp_events_fixture.py"))]}

    async def run() -> None:
        async with connected(tmp_path, fixture) as connection:
            watch = connection.watch("issue.created", HARBOR)
            await listening(watch)
            await connection.call("emit", {"id": "one"})
            assert (await until(watch, 1))[0] == ["one"]
            with contextlib.suppress(Exception):
                await connection.call("die", {})
            assert (await listening(watch)).truncated
            await connection.call("emit", {"id": "two"})
            assert (await until(watch, 1))[0] == ["two"]
            await watch.aclose()

    asyncio.run(run())


def test_a_cancelled_opening_takes_its_request_with_it() -> None:
    async def run(cancel_at: str) -> None:
        tap, going = mcp_events.StreamTap(), asyncio.Event()
        running: set[str] = set()

        async def send() -> None:
            running.add("call")
            going.set()
            try:
                if cancel_at == "sent":
                    tap._opening.sent.set()  # type: ignore[union-attr]
                await asyncio.Event().wait()
            finally:
                running.discard("call")

        async def listen() -> None:
            async with tap.open(send):
                await asyncio.Event().wait()

        listening_task = asyncio.create_task(listen())
        await going.wait()
        listening_task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await listening_task
        assert not running and not tap._streams and tap._opening is None
        assert asyncio.all_tasks() == {asyncio.current_task()}

    for moment in ("unsent", "sent"):
        asyncio.run(run(moment))


def test_a_cancelled_restart_can_be_tried_again(tmp_path: Path) -> None:
    server = EventServer()

    async def run() -> None:
        async with connected(tmp_path, {"url": http.url}) as connection:
            real, held = connection._task, asyncio.create_task(asyncio.Event().wait())
            connection._task = held
            restart = asyncio.create_task(connection.restart())
            await asyncio.sleep(0.01)
            restart.cancel()
            with pytest.raises(asyncio.CancelledError):
                await restart
            held.cancel()
            await asyncio.wait({real}, timeout=5)
            connection.status.state = "failed"
            watch = connection.watch("issue.created", HARBOR)
            await listening(watch)
            await watch.aclose()

    with HttpFixture(server) as http:
        asyncio.run(run())
