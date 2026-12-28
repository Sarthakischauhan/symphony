from __future__ import annotations

import asyncio

import pytest
from core_ai.types import Message, StreamEvent

from core_harness import Addon, CoreHarness, GuardrailTripped, HarnessConfig, Tool, ToolResult


class Registry:
    def __init__(self) -> None:
        self.requests: list[list[str]] = []

    async def stream(self, model_id, messages, tools):
        self.requests.append([str(message.content) for message in messages])
        if messages[-1].content == "use":
            yield StreamEvent(type="toolcall_start", tool_call_id="1", tool_name="echo")
            yield StreamEvent(type="toolcall_delta", delta='{"text": "model"}')
        else:
            yield StreamEvent(type="text_delta", delta="secret" if messages[-1].content == "leak" else "ok")
        yield StreamEvent(type="done")


class Rewrite(Addon):
    name = "rewrite"

    async def before_model(self, **payload):
        payload["messages"].append(Message(role="user", content="extra")) if payload["turn"] == 1 else None

    async def before_tool(self, **payload):
        payload["arguments"]["text"] = "edited"

    async def after_tool(self, **payload):
        return ToolResult(status="success", content=payload["result"].content + " redacted")


class Guard(Addon):
    name = "guard"

    async def check_input(self, **payload):
        return "blocked word" if "forbidden" in payload["content"] else None

    async def check_output(self, **payload):
        return "leaked" if "secret" in payload["output_text"] else None


def _echo(text: str) -> str:
    return text


def _harness(registry: Registry, *addons: Addon) -> CoreHarness:
    return CoreHarness(registry=registry, model_id="fake:m", system_prompt="s", config=HarnessConfig(),
                       tools=[Tool(_echo, name="echo")], addons=list(addons))


def test_hooks_edit_the_request_the_arguments_and_the_result() -> None:
    registry = Registry()

    result = asyncio.run(_harness(registry, Rewrite()).run("use"))

    assert [m.content for m in result.messages if m.role == "tool"] == ["edited redacted"]
    assert registry.requests[1][-1] == "extra"
    assert "extra" not in [m.content for m in result.messages]


@pytest.mark.parametrize(("prompt", "stage", "calls"), [("forbidden", "input", 0), ("leak", "output", 1)])
def test_guardrails_fail_the_run_and_keep_the_text_out_of_history(prompt, stage, calls) -> None:
    registry = Registry()
    harness = _harness(registry, Guard())

    with pytest.raises(GuardrailTripped) as caught:
        asyncio.run(harness.run(prompt))

    assert caught.value.stage == stage and len(registry.requests) == calls
    asyncio.run(harness.run("next"))
    assert registry.requests[-1] == (["s", "next"] if stage == "input" else ["s", "leak", "next"])


def test_after_tool_may_return_just_the_new_content() -> None:
    class Redact(Addon):
        name = "redact"

        async def after_tool(self, **payload):
            return "redacted"

    result = asyncio.run(_harness(Registry(), Redact()).run("use"))

    assert [m.content for m in result.messages if m.role == "tool"] == ["redacted"]
