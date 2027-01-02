"""The prompt-cache contract: every provider's request must keep its cacheable prefix intact.

Each provider caches by matching the start of a request against a prefix it already
processed, so a request that edits, reorders or drops an earlier message loses the
whole conversation layer. These tests are the workflow check for that: they fail when a
change to a provider, the harness or compaction breaks a rule the provider documents.

Rules, and where they come from:

- Anthropic: cache prefix order is tools, system, messages; a change to the tool list or
  the system prompt invalidates everything after it. The top-level ``cache_control``
  moves the breakpoint to the last cacheable block, so the conversation only grows at
  its tail.
  https://platform.claude.com/docs/en/build-with-claude/prompt-caching
- OpenAI: caching is automatic; ``prompt_cache_key`` routes a session to the machine that
  holds its cache and is derived from model, system prompt and tools, so it survives a
  conversation rewrite. A system prompt moved out of ``input`` (``instructions`` on
  Codex) leaves the cached prefix.
  https://developers.openai.com/api/docs/guides/prompt-caching
- Gemini: implicit caching, nothing to send. A prefix edit still misses.
- OpenRouter: named models need explicit breakpoints; sticky routing uses ``x-session-id``.
  https://openrouter.ai/docs/guides/best-practices/prompt-caching
- Vercel: ``caching: "auto"`` adds markers that assume the history only grows at the tail;
  ``x-session-affinity`` pins the provider.
  https://vercel.com/docs/ai-gateway/models-and-providers/automatic-caching
- Grok: caching starts at the first message; ``x-grok-conv-id`` is the cache key, and an
  edit to an earlier message breaks the cache from there.
  https://docs.grok.com/developers/advanced-api-usage/prompt-caching
- Ollama and local servers: no documented chat-completions cache field; not asserted.
"""

from __future__ import annotations

from typing import Any

import pytest
from core_ai.providers.affinity import session_headers
from core_ai.types import Message

# Every model id the workspace routes, one per provider family that has a documented
# caching rule. Keep in step with core_ai/src/core_ai/providers/factory.py.
CACHED_MODELS = [
    "anthropic:claude-opus-5-6",
    "openai:gpt-5.6",
    "gemini:gemini-3.1-pro-preview",
    "openrouter:qwen/qwen3-max",
    "openrouter:anthropic/claude-opus-5-6",
    "vercel:anthropic/claude-opus-5-6",
    "grok:grok-4.7",
]
ROUTED_BY_HEADER = ("grok:grok-4.7", "openrouter:anthropic/claude-opus-5-6", "vercel:anthropic/claude-opus-5-6")

CONVERSATION = [
    Message(role="system", content="Rules"),
    Message(role="user", content="Fix the failing test"),
    Message(role="assistant", content="", tool_calls=[
        {"id": "c1", "type": "function", "function": {"name": "read", "arguments": "{}"}}]),
    Message(role="tool", tool_call_id="c1", content="text"),
]


def test_every_routed_model_keeps_one_cache_header_for_the_whole_session() -> None:
    """A stable session digest is what pins a conversation to the server holding its cache."""
    first = {model: session_headers(model, "session-1") for model in ROUTED_BY_HEADER}
    second = {model: session_headers(model, "session-1") for model in ROUTED_BY_HEADER}
    assert first == second
    assert all(len(headers) == 1 for headers in first.values())
    # A different session must name a different cache slot.
    for model in ROUTED_BY_HEADER:
        assert session_headers(model, "session-2") != first[model]
    # The header value is a digest: the session id itself never leaves the machine.
    assert all("session-1" not in value for headers in first.values() for value in headers.values())


def test_anthropic_keeps_cache_breakpoints_on_tools_system_and_tail() -> None:
    """Tools and system are the prefix anchors: losing them loses the whole conversation."""
    payload = _anthropic_payload(CONVERSATION)
    assert payload["system"][-1]["cache_control"] == {"type": "ephemeral"}
    assert payload["tools"][-1]["cache_control"] == {"type": "ephemeral"}
    assert payload["cache_control"] == {"type": "ephemeral"}
    # The conversation may only carry a breakpoint at its tail.
    assert "cache_control" not in str(payload["messages"][:-1])


def test_anthropic_marks_the_tail_after_a_thinking_block_on_a_proxy() -> None:
    """On a proxy the marker has to sit on the last message block, after any replayed thinking."""
    from core_ai.providers.anthropic import AnthropicProvider

    tools = [{"name": "read", "description": "Read", "parameters": {"type": "object", "properties": {}}}]
    base = [Message(role="system", content="Rules"), Message(role="user", content="Fix the failing test")]
    provider = AnthropicProvider(api_key="k", base_url="https://proxy.example")
    prefix = provider._messages_payload(base, provider._seed(base, tools))[2]  # noqa: SLF001
    thinking = Message(role="assistant", content="I will look")
    thinking.provider_state = {  # the signature must match for the block to be replayed
        "anthropic_prefix": prefix, "assistant_signature": thinking.assistant_signature(),
        "anthropic_thinking": [[0, {"type": "thinking", "thinking": "hmm", "signature": "s"}]],
    }
    payload = provider._build_stream_payload("claude-opus-5-6", [*base, thinking], tools, None, None, None)  # noqa: SLF001
    tail = payload["messages"][-1]["content"]
    assert isinstance(tail, list) and tail[-1]["type"] == "text"
    assert tail[-1]["cache_control"] == {"type": "ephemeral"}


def test_openai_cache_key_ignores_the_conversation_so_compaction_cannot_change_it() -> None:
    from core_ai.providers.openai_responses import prompt_cache_key

    tools = [{"name": "read", "description": "Read", "parameters": {"type": "object", "properties": {}}}]
    key = prompt_cache_key("gpt-5.6", CONVERSATION, tools)
    rewritten = [CONVERSATION[0], Message(role="user", content="[compacted earlier context]\nsummary")]
    assert prompt_cache_key("gpt-5.6", rewritten, tools) == key
    # A tool or system change is the one thing that may move the key.
    assert prompt_cache_key("gpt-5.6", CONVERSATION, tools[:0]) != key
    assert prompt_cache_key("gpt-5.6", [Message(role="system", content="Other"), *CONVERSATION[1:]],
                            tools) != key


def test_codex_sends_the_system_prompt_as_the_first_developer_message() -> None:
    """GPT-6.2 appends top-level instructions after input, where they are billed uncached."""
    from core_ai.providers.openai_responses import responses_payload

    payload, _ = responses_payload("gpt-5.6-luna", CONVERSATION, codex=True)
    assert "instructions" not in payload
    first = payload["input"][0]
    assert first["role"] == "developer" and first["type"] == "message"
    assert first["content"] == [{"type": "input_text", "text": "Rules"}]
    # Everything after the system prompt keeps its place and order.
    rest = payload["input"][1:]
    assert rest[0]["role"] == "user"
    assert [item["type"] for item in rest[1:]] == ["function_call", "function_call_output"]


def test_a_non_codex_responses_request_keeps_the_system_message_in_input() -> None:
    """The public Responses API already carries the system prompt inside the cached input."""
    from core_ai.providers.openai_responses import responses_payload

    payload, _ = responses_payload("gpt-5.6", CONVERSATION)
    assert "instructions" not in payload
    assert payload["input"][0] == {"role": "system", "content": "Rules"}


def test_openai_keeps_the_system_prompt_inside_the_cached_input() -> None:
    """On GPT-6.2+ ``instructions`` is billed uncached, so the system text stays in input."""
    from core_ai.providers.openai_responses import responses_input

    items, instructions = responses_input(CONVERSATION, codex=False)
    assert instructions == ""
    assert any(item.get("role") == "system" for item in items)


def test_a_compaction_rewrite_keeps_the_leading_prefix_that_is_cached() -> None:
    """Compaction may replace the middle, but the first system message and task must survive."""
    from core_harness.compaction import plan_keep_drop

    long_conversation = [*CONVERSATION, *(Message(role="assistant", content="a" * 200) for _ in range(30))]
    plan = plan_keep_drop(long_conversation, keep_recent_tools=4, tokens_used=2_000)
    summary = Message(role="user", content="[compacted earlier context]\nsummary")
    assembled = plan.assemble(summary)
    assert assembled[0].role == "system" and assembled[0].content == "Rules"
    assert assembled[1].role == "user" and assembled[1].content == "Fix the failing test"


def _anthropic_payload(messages: list[Message], *, base_url: str | None = None) -> dict[str, Any]:
    from core_ai.providers.anthropic import AnthropicProvider

    tools = [{"name": "read", "description": "Read", "parameters": {"type": "object", "properties": {}}}]
    provider = AnthropicProvider(api_key="k", base_url=base_url) if base_url else AnthropicProvider(api_key="k")
    return provider._build_stream_payload("claude-opus-5-6", messages, tools, None, None, None)  # noqa: SLF001


def _as_blocks(content: Any) -> list[Any]:
    if isinstance(content, str):
        return [{"type": "text", "text": content}]
    if isinstance(content, list):
        return content
    return []


pytestmark = pytest.mark.filterwarnings("ignore::DeprecationWarning")
