from __future__ import annotations

import asyncio
import json
import time

from core_ai.types import StreamEvent

from core_harness import CoreHarness, HarnessConfig, Tool


class Registry:
    def __init__(self, *names: str) -> None:
        self.names = names
        self.offered: list[list[str]] = []

    async def stream(self, model_id, messages, tools):
        self.offered.append([tool["name"] for tool in tools])
        if len(self.offered) == 1:
            for index, name in enumerate(self.names):
                yield StreamEvent(type="toolcall_start", content_index=index, tool_call_id=name, tool_name=name)
                yield StreamEvent(type="toolcall_delta", content_index=index, delta=json.dumps({}))
        else:
            yield StreamEvent(type="text_delta", delta="ok")
        yield StreamEvent(type="done")


async def _slow() -> str:
    await asyncio.sleep(5)
    return "late"


def _blocking() -> str:
    time.sleep(0.2)
    return "late"


def _broken() -> str:
    raise ValueError("internal detail")


async def _own_timeout() -> str:
    raise TimeoutError("upstream")


def test_timeouts_error_messages_and_disabled_tools() -> None:
    tools = [
        Tool(_slow, name="slow", timeout=0.01),
        Tool(_blocking, name="blocking", timeout=0.01),
        Tool(_broken, name="broken", on_error=lambda exc: "try again later"),
        Tool(_own_timeout, name="upstream", on_error=lambda exc: f"service: {exc}"),
        Tool(_broken, name="hidden", enabled=lambda: False),
    ]
    registry = Registry("slow", "blocking", "broken", "upstream", "hidden")
    harness = CoreHarness(registry=registry, model_id="fake:m", system_prompt="s", config=HarnessConfig(),
                          tools=tools)

    result = asyncio.run(harness.run("go"))

    assert registry.offered[0] == ["slow", "blocking", "broken", "upstream"]
    assert [message.content for message in result.messages if message.role == "tool"] == [
        "[tool:timeout] TimeoutError: tool exceeded its 0.01s timeout",
        "[tool:timeout] TimeoutError: tool exceeded its 0.01s timeout",
        "[tool:error] ValueError: try again later",
        "[tool:error] TimeoutError: service: upstream",
        "[tool:error] KeyError: Tool 'hidden' is not available.",
    ]
