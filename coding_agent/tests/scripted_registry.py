"""Mock provider that replays scripted tool-call turns (no network)."""

from __future__ import annotations

import asyncio
import json

from coding_agent.addons.compaction.prompts import COMPACTION_SYSTEM_PROMPT
from coding_agent.addons.recap import RECAP_SYSTEM_PROMPT
from core_ai.content import text_from_content
from core_ai.types import Message, StreamEvent

from core_harness import InteractionPort

Turn = list[tuple[str, dict]]


def first_user_text(messages: list[Message]) -> str:
    return next(
        (
            text_from_content(m.content)
            for m in messages
            if m.role == "user" and not text_from_content(m.content).startswith("[compacted")
        ),
        "",
    )


class NoQuestions(InteractionPort):
    """Fails the call that asks, so a test notices a prompt nobody would see."""

    async def request_user_input(self, **question: object) -> str:
        raise AssertionError(f"unexpected prompt: {question.get('question')}")


class ScriptedRegistry:

    def __init__(self, scripts: dict[str, list[Turn]], *, delay: float = 0.0) -> None:
        self.scripts = scripts
        self.delay = delay
        self.calls: list[list[Message]] = []
        self.steps: dict[str, int] = {}

    async def aclose(self) -> None:
        return None

    async def stream(self, model_id, messages, tools=None, **kwargs):
        del model_id, tools, kwargs
        if messages and messages[0].content == COMPACTION_SYSTEM_PROMPT:
            yield StreamEvent(type="text_delta", delta="- summary of dropped turns")
            yield StreamEvent(type="done")
            return
        if messages and messages[0].content == RECAP_SYSTEM_PROMPT:
            yield StreamEvent(type="text_delta", delta="Scripted turn recap.")
            yield StreamEvent(type="done")
            return
        self.calls.append(list(messages))
        if self.delay:
            await asyncio.sleep(self.delay)
        key = first_user_text(messages)
        turns = self.scripts.get(key, [])
        step = self.steps[key] = self.steps.get(key, -1) + 1
        if step < len(turns):
            for index, (name, args) in enumerate(turns[step]):
                call_id = f"call-{step}-{index}-{len(self.calls)}"
                payload = dict(args)
                payload.setdefault(
                    "activity",
                    {"verb": "Testing", "reason": "Replay a scripted tool call."},
                )
                yield StreamEvent(type="toolcall_start", content_index=index, tool_call_id=call_id, tool_name=name)
                yield StreamEvent(type="toolcall_delta", content_index=index, delta=json.dumps(payload))
        else:
            yield StreamEvent(type="text_delta", delta="all done")
        yield StreamEvent(type="done")


def test_recap_evidence_skips_the_turn_context_note() -> None:
    from core_ai.types import Message
    from core_harness import TURN_CONTEXT_MARK, HarnessResult

    from coding_agent.addons.recap import recap_evidence

    result = HarnessResult(output_text="done", messages=[
        Message(role="user", content="fix the bug"), Message(role="user", content=f"{TURN_CONTEXT_MARK}\n\nplan")])

    assert '"request": "fix the bug"' in recap_evidence(result)
