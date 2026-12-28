"""A tool with ``requires_approval`` asks the user inside the run."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import pytest
from coding_agent.config.config import ensure_spawn_settings
from core_ai.types import StreamEvent

from coding_agent import CodingAgent
from core_harness import EventSink, InteractionPort, Tool


def _rule(action: str) -> dict:
    return {"rules": [{"tool": "addon:deploy", "match": "*", "action": action}]}


class Registry:
    async def stream(self, model_id, messages, tools=None, **kwargs: Any):
        if messages[-1].role == "user":
            yield StreamEvent(type="toolcall_start", tool_call_id="c1", tool_name="deploy")
        else:
            yield StreamEvent(type="text_delta", delta="ok")
        yield StreamEvent(type="done")

    async def aclose(self) -> None: ...


class Answers(InteractionPort):
    def __init__(self, answer: str) -> None:
        super().__init__()
        self.answer_with = answer
        self.questions: list[str] = []

    async def request_user_input(self, **question: Any) -> str:
        self.questions.append(question["question"])
        return self.answer_with


@pytest.mark.parametrize(
    ("answer", "rules", "unattended", "asked", "ran"),
    [
        ("Allow once", {}, False, 1, True),
        ("Deny", {}, False, 1, False),
        ("Allow once", _rule("ask"), False, 1, True),
        ("Deny", _rule("allow"), False, 0, True),
        ("Allow once", _rule("deny"), False, 0, False),
        ("Allow once", {}, True, 0, False),
    ],
)
def test_addon_style_tool_is_gated(
    tmp_path: Path, answer: str, rules: dict, unattended: bool, asked: int, ran: bool,
) -> None:
    deployed: list[str] = []
    config = ensure_spawn_settings(tmp_path, overrides={
        "learning": {"enabled": False}, "approvals": rules, "unattended": unattended,
    })
    port = Answers(answer)
    agent = CodingAgent(
        registry=Registry(), model_id="fake:test-model", workspace=tmp_path, config=config,  # type: ignore[arg-type]
        sink=EventSink(port),
        tools=[Tool(lambda: deployed.append("x") or "deployed", name="deploy", requires_approval=True)],
    )

    async def scenario() -> None:
        try:
            await agent.run("ship it")
        finally:
            await agent.shutdown()

    asyncio.run(scenario())

    assert len(port.questions) == asked and bool(deployed) is ran
