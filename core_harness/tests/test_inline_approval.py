"""An ``approver`` answers approval requests without pausing the run."""

from __future__ import annotations

import asyncio

import pytest
from core_ai.types import StreamEvent

from core_harness import CoreHarness, HarnessConfig, Tool, ToolCall


class Registry:
    async def stream(self, model_id, messages, tools):
        if messages[-1].role == "user":
            yield StreamEvent(type="toolcall_start", tool_call_id="c1", tool_name="deploy")
        else:
            yield StreamEvent(type="text_delta", delta=str(messages[-1].content))
        yield StreamEvent(type="done")


@pytest.mark.parametrize(("decision", "ran"), [(True, True), (False, False)])
def test_approver_decides_within_the_run(decision: bool, ran: bool) -> None:
    deployed: list[str] = []
    asked: list[str] = []

    async def approver(call: ToolCall) -> bool:
        asked.append(call.name)
        return decision

    harness = CoreHarness(
        registry=Registry(), model_id="fake:model", system_prompt="s", config=HarnessConfig(), approver=approver,
        tools=[Tool(lambda: deployed.append("x") or "deployed", name="deploy", requires_approval=True)])

    result = asyncio.run(harness.run("go"))

    assert result.stop_reason == "completed" and not result.approvals
    assert asked == ["deploy"] and bool(deployed) is ran
