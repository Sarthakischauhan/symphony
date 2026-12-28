from __future__ import annotations

import asyncio

import pytest
from core_ai.types import Message, StreamEvent

from core_harness import CoreHarness, HarnessConfig, NullPersistence, PersistenceAddon


class Registry:
    def __init__(self) -> None:
        self.requests: list[list[str]] = []

    async def stream(self, model_id, messages, tools):
        self.requests.append([str(message.content) for message in messages])
        yield StreamEvent(type="text_delta", delta=f"reply {len(self.requests)}")
        yield StreamEvent(type="done")


def _harness(registry: Registry, **kwargs) -> CoreHarness:
    return CoreHarness(registry=registry, model_id="fake:m", system_prompt="s", config=HarnessConfig(), **kwargs)


def test_a_session_remembers_and_forks_independently() -> None:
    registry = Registry()
    harness = _harness(registry)

    async def run() -> None:
        await harness.run("one", session_id="a")
        await harness.run("two", session_id="a")
        forked = await harness.fork_session("a")
        await harness.run("branch", session_id=forked)
        await harness.run("three", session_id="a")
        await harness.run("fresh", session_id="b")

    asyncio.run(run())

    assert registry.requests[1] == ["s", "one", "reply 1", "two"]
    assert registry.requests[2][-3:] == ["two", "reply 2", "branch"]
    assert "branch" not in registry.requests[3]
    assert registry.requests[4] == ["s", "fresh"]


def test_an_explicit_conversation_wins_and_storage_can_be_turned_off() -> None:
    registry = Registry()
    forgetful = _harness(registry, addons=[PersistenceAddon(NullPersistence())])

    async def run() -> None:
        await forgetful.run("one")
        await forgetful.run("two")
        harness = _harness(registry)
        await harness.run("three")
        await harness.run("four", conversation=[Message(role="user", content="given")])

    asyncio.run(run())

    assert registry.requests[1] == ["s", "two"]
    assert registry.requests[3] == ["s", "given", "four"]


def test_the_running_session_cannot_be_forked() -> None:
    class Gated:
        def __init__(self) -> None:
            self.started, self.release = asyncio.Event(), asyncio.Event()
            self.release.set()

        async def stream(self, model_id, messages, tools):
            self.started.set()
            await self.release.wait()
            yield StreamEvent(type="text_delta", delta="ok")
            yield StreamEvent(type="done")

    async def run():
        registry = Gated()
        harness = CoreHarness(registry=registry, model_id="fake:m", system_prompt="s", config=HarnessConfig())
        await harness.run("first", session_id="a")
        await harness.run("other", session_id="b")
        registry.started.clear()
        registry.release.clear()
        active = asyncio.create_task(harness.run("second", session_id="a"))
        await registry.started.wait()
        with pytest.raises(RuntimeError, match="while it is running"):
            await harness.fork_session("a")
        assert await harness.fork_session("b")
        registry.release.set()
        await active
        assert await harness.fork_session("a")

    asyncio.run(run())
