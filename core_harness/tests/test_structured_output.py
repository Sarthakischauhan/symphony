from __future__ import annotations

import asyncio
import json

import pytest
from core_ai.types import StreamEvent
from pydantic import BaseModel

from core_harness import (
    ChildConfig,
    ChildIdentity,
    CoreHarness,
    HarnessConfig,
    OutputNotProduced,
    SubagentAddon,
    Tool,
)


class Verdict(BaseModel):
    passed: bool
    reasons: list[str]


class Registry:
    """Each reply is text, or the arguments of a ``final_output`` call."""

    def __init__(self, *replies: object) -> None:
        self.replies = list(replies)
        self.requests: list[list] = []

    async def stream(self, model_id, messages, tools):
        self.requests.append(list(messages))
        reply = self.replies.pop(0)
        if isinstance(reply, str):
            yield StreamEvent(type="text_delta", delta=reply)
        else:
            yield StreamEvent(type="toolcall_start", tool_call_id=str(len(self.requests)), tool_name="final_output")
            yield StreamEvent(type="toolcall_delta", delta=json.dumps(reply))
        yield StreamEvent(type="done")


def _harness(registry: Registry, output_type, **kwargs) -> CoreHarness:
    return CoreHarness(registry=registry, model_id="fake:m", system_prompt="s", config=HarnessConfig(),
                       output_type=output_type, **kwargs)


def test_run_returns_a_validated_value_after_a_correction() -> None:
    registry = Registry({"passed": "maybe"}, {"passed": True, "reasons": ["ok"]})

    result = asyncio.run(_harness(registry, Verdict).run("review"))

    assert result.output == Verdict(passed=True, reasons=["ok"])
    assert Verdict.model_validate_json(result.output_text) == result.output
    assert str(registry.requests[1][-1].content).startswith("[tool:error] ValidationError")


def test_non_object_types_are_wrapped_and_each_run_starts_fresh() -> None:
    harness = _harness(Registry({"result": [1, 2]}, {"result": [3]}), list[int])

    assert asyncio.run(harness.run("a")).output == [1, 2]
    assert asyncio.run(harness.run("b")).output == [3]


def test_text_answers_are_reminded_then_fail() -> None:
    registry = Registry("no", "still no", "never")

    with pytest.raises(OutputNotProduced):
        asyncio.run(_harness(registry, Verdict).run("review"))
    assert len(registry.requests) == 3


def test_children_do_not_get_the_output_tool() -> None:
    harness = _harness(Registry(), Verdict, addons=[SubagentAddon()])
    identity = ChildIdentity(agent_id="c", parent_id=harness.agent_id, spawn_depth=1, label="", prompt_text="",
                             sink=harness.sink, parent_session_id="p", tool_call_id="")
    child = harness.find_addon(SubagentAddon).build_child(harness, identity, config=ChildConfig())

    assert "final_output" not in child.tools


def test_a_final_output_that_keeps_failing_is_not_retried_forever() -> None:
    class Invalid:
        turns = 0

        async def stream(self, model_id, messages, tools):
            self.turns += 1
            yield StreamEvent(type="toolcall_start", tool_call_id=str(self.turns), tool_name="final_output")
            yield StreamEvent(type="toolcall_delta", delta='{"result": 5}')
            yield StreamEvent(type="done")

    registry = Invalid()
    harness = CoreHarness(registry=registry, model_id="fake:m", system_prompt="s",
                          config=HarnessConfig(max_turns=8), output_type=str)

    with pytest.raises(OutputNotProduced):
        asyncio.run(harness.run("go"))
    assert registry.turns == 3


def test_a_failed_final_output_after_a_valid_one_does_not_end_the_run() -> None:
    class Both:
        turns = 0

        async def stream(self, model_id, messages, tools):
            self.turns += 1
            values = [True, "maybe"] if self.turns == 1 else [False]
            for index, value in enumerate(values):
                yield StreamEvent(type="toolcall_start", content_index=index, tool_call_id=f"{self.turns}-{index}",
                                  tool_name="final_output")
                yield StreamEvent(type="toolcall_delta", content_index=index,
                                  delta=json.dumps({"passed": value, "reasons": []}))
            yield StreamEvent(type="done")

    result = asyncio.run(_harness(Both(), Verdict).run("review"))

    assert result.output == Verdict(passed=False, reasons=[])


def test_a_final_output_answered_by_resume_ends_the_run() -> None:
    class Once:
        turns = 0

        async def stream(self, model_id, messages, tools):
            self.turns += 1
            if self.turns == 1:
                for index, (name, arguments) in enumerate([("act", "{}"), ("final_output", '{"result": 1}')]):
                    yield StreamEvent(type="toolcall_start", content_index=index, tool_call_id=name, tool_name=name)
                    yield StreamEvent(type="toolcall_delta", content_index=index, delta=arguments)
            else:
                yield StreamEvent(type="text_delta", delta="done")
            yield StreamEvent(type="done")

    def act() -> str:
        return "acted"

    registry = Once()
    harness = CoreHarness(registry=registry, model_id="fake:m", system_prompt="s", config=HarnessConfig(),
                          output_type=int, tools=[Tool(act, name="act", requires_approval=True)])

    async def run():
        await harness.run("go", session_id="s")
        return await harness.resume({"act": True}, session_id="s")

    assert asyncio.run(run()).output == 1
    assert registry.turns == 1
