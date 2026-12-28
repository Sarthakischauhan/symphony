from __future__ import annotations

import asyncio

from core_ai.types import ModelSettings, StreamEvent

from core_harness import CoreHarness, HarnessConfig, Tool


class Registry:
    def __init__(self) -> None:
        self.seen: list[ModelSettings] = []

    async def stream(self, model_id, messages, tools, settings=None):
        self.seen.append(settings)
        if len(self.seen) == 1:
            yield StreamEvent(type="toolcall_start", tool_call_id="1", tool_name="ping")
        else:
            yield StreamEvent(type="text_delta", delta="ok")
        yield StreamEvent(type="done")


def test_forced_tool_choice_applies_until_a_tool_has_run() -> None:
    def ping() -> str:
        return "pong"

    registry = Registry()
    harness = CoreHarness(registry=registry, model_id="fake:m", system_prompt="s", config=HarnessConfig(),
                          tools=[Tool(ping)], model_settings=ModelSettings(temperature=0.1, tool_choice="required"))

    asyncio.run(harness.run("go"))

    assert [(s.temperature, s.tool_choice) for s in registry.seen] == [(0.1, "required"), (0.1, None)]
