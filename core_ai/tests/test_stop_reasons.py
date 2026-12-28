from __future__ import annotations

import pytest
from core_ai.providers.anthropic import _AnthropicStreamParser
from core_ai.providers.gemini import _GeminiStreamParser
from core_ai.providers.openai_chat import _ChatStreamParser


def _reasons(events) -> list[str]:
    return [event.incomplete_reason for event in events if event.type == "incomplete"]


@pytest.mark.parametrize(("stop_reason", "expected"), [
    ("max_tokens", ["max_output_tokens"]), ("refusal", ["refusal"]),
    ("model_context_window_exceeded", ["context_window_exceeded"]), ("end_turn", []), ("tool_use", []),
])
def test_anthropic_stop_reason(stop_reason, expected) -> None:
    parser = _AnthropicStreamParser()
    parser.feed({"type": "message_delta", "delta": {"stop_reason": stop_reason}})
    assert _reasons(parser.finish()) == expected


@pytest.mark.parametrize(("finish_reason", "expected"), [
    ("length", ["max_output_tokens"]), ("content_filter", ["content_filter"]), ("stop", []), (None, []),
])
def test_chat_completions_finish_reason(finish_reason, expected) -> None:
    choice = {"delta": {}, "finish_reason": finish_reason}
    assert _reasons(_ChatStreamParser().feed({"choices": [choice]})) == expected


@pytest.mark.parametrize(("finish_reason", "expected"), [
    ("MAX_TOKENS", ["max_output_tokens"]), ("SAFETY", ["content_filter"]), ("STOP", []),
])
def test_gemini_finish_reason(finish_reason, expected) -> None:
    assert _reasons(_GeminiStreamParser().feed({"candidates": [{"finishReason": finish_reason}]})) == expected
