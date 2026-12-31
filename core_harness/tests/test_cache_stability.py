"""Each request of a session must start with the one before it, or the provider's prompt cache misses."""

from __future__ import annotations

import asyncio
from typing import Any

from core_ai.types import StreamEvent

from core_harness import Addon, CoreHarness, HarnessConfig, Tool


class Registry:
    def __init__(self) -> None:
        self.requests: list[list[dict[str, Any]]] = []
        self.options: list[dict[str, Any]] = []

    async def stream(self, model_id, messages, tools, **options):
        self.requests.append([{"tools": tools}, *(message.model_dump() for message in messages)])
        self.options.append(options)
        if messages[-1].role != "tool":
            yield StreamEvent(type="toolcall_start", tool_call_id=f"c{len(self.requests)}", tool_name="ping")
        else:
            yield StreamEvent(type="text_delta", delta="ok")
        yield StreamEvent(type="done")


class News(Addon):
    name = "news"

    def __init__(self) -> None:
        self.told = ["one job runs", "one job runs", "two jobs run", ""]

    async def before_turn(self, *, turn, messages, context, **_) -> None:
        if not turn:
            context["news"] = self.told.pop(0)


def test_requests_only_grow_within_and_across_runs() -> None:
    def ping() -> str:
        return "pong"

    registry = Registry()
    harness = CoreHarness(registry=registry, model_id="openrouter:a/b", system_prompt="s", config=HarnessConfig(),
                          tools=[Tool(ping)], session_id="chat", addons=[News()])

    async def talk() -> None:
        for said in ("a", "b", "c", "d"):
            await harness.run(said)

    asyncio.run(talk())
    assert len(registry.requests) == 8
    for earlier, later in zip(registry.requests, registry.requests[1:]):
        assert later[: len(earlier)] == earlier
    assert len({str(options["extra_headers"]) for options in registry.options}) == 1
    assert "x-session-id" in registry.options[0]["extra_headers"]
