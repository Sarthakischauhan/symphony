"""The recap is about the request, not the harness turn note."""

from __future__ import annotations

from coding_agent.runtime.recap import recap_evidence
from core_ai.types import Message

from core_harness import TURN_CONTEXT_MARK, HarnessResult


def test_recap_evidence_skips_the_turn_context_note() -> None:
    result = HarnessResult(output_text="done", messages=[
        Message(role="user", content="fix the bug"), Message(role="user", content=f"{TURN_CONTEXT_MARK}\n\nplan")])

    assert '"request": "fix the bug"' in recap_evidence(result)
