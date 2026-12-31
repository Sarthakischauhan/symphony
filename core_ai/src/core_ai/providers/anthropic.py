from __future__ import annotations

import hashlib
import json
from typing import Any, AsyncGenerator, Dict, List, Optional, Union

import httpx

from core_ai.content import to_anthropic_blocks
from core_ai.models import get_model
from core_ai.providers.base import BaseProvider
from core_ai.providers.connection_pool import provider_client
from core_ai.providers.http import (
    apply_refreshed_credentials,
    is_auth_failure,
    iter_sse_json,
    stream_with_retries,
)
from core_ai.providers.settings import apply_anthropic
from core_ai.types import Message, ModelSettings, StreamEvent

ANTHROPIC_BASE_URL = "https://api.anthropic.com"
DEFAULT_MAX_TOKENS = 8192
EFFORT_MAX_TOKENS = 64_000
_EPHEMERAL = {"type": "ephemeral"}
_INCOMPLETE_REASONS = {
    "max_tokens": "max_output_tokens",
    "model_context_window_exceeded": "context_window_exceeded",
    "refusal": "refusal",
}

Content = Union[str, List[Dict[str, Any]]]


class AnthropicProvider(BaseProvider):
    def __init__(
        self,
        api_key: str,
        base_url: str = ANTHROPIC_BASE_URL,
        transport: Optional[httpx.AsyncBaseTransport] = None,
        api_version: str = "2023-06-01",
        extra_headers: Optional[Dict[str, str]] = None,
        use_bearer: bool = False,
        credential_refresher: Optional[Any] = None,
    ):
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self._client = provider_client(transport)
        self.api_version = api_version
        self.extra_headers = dict(extra_headers or {})
        self.use_bearer = use_bearer
        self.credential_refresher = credential_refresher

    async def stream(
        self,
        model_name: str,
        messages: List[Message],
        tools: Optional[List[Dict[str, Any]]] = None,
        max_output_tokens: Optional[int] = None,
        reasoning_effort: Optional[str] = None,
        extra_headers: Optional[Dict[str, str]] = None,
        settings: Optional[ModelSettings] = None,
    ) -> AsyncGenerator[StreamEvent, None]:
        del extra_headers

        async def attempt() -> AsyncGenerator[StreamEvent, None]:
            try:
                async for event in self._stream_once(
                    model_name,
                    messages,
                    tools,
                    max_output_tokens=max_output_tokens,
                    reasoning_effort=reasoning_effort,
                    settings=settings,
                ):
                    yield event
            except Exception as exc:
                if not is_auth_failure(exc) or not self._refresh_credentials():
                    raise
                async for event in self._stream_once(
                    model_name,
                    messages,
                    tools,
                    max_output_tokens=max_output_tokens,
                    reasoning_effort=reasoning_effort,
                    settings=settings,
                ):
                    yield event

        async for event in stream_with_retries(attempt):
            yield event

    async def aclose(self) -> None:
        await self._client.aclose()

    def _refresh_credentials(self) -> bool:
        refresher = self.credential_refresher
        if refresher is None:
            return False
        try:
            refreshed = refresher(self)
        except Exception:
            return False
        return apply_refreshed_credentials(self, refreshed)

    def _build_stream_payload(
        self,
        model_name: str,
        messages: List[Message],
        tools: Optional[List[Dict[str, Any]]] = None,
        max_output_tokens: Optional[int] = None,
        reasoning_effort: Optional[str] = None,
        settings: Optional[ModelSettings] = None,
    ) -> Dict[str, Any]:
        system, payload_messages, _ = self._messages_payload(messages, self._seed(messages, tools))
        effort = _effort_value(model_name, reasoning_effort)
        payload: Dict[str, Any] = {
            "model": model_name,
            "max_tokens": max_output_tokens or (DEFAULT_MAX_TOKENS if effort is None else EFFORT_MAX_TOKENS),
            "stream": True,
            "messages": payload_messages,
        }
        if effort is not None:
            payload["output_config"] = {"effort": effort}
        if self.base_url == ANTHROPIC_BASE_URL:
            payload["cache_control"] = _EPHEMERAL
        else:
            payload["messages"] = _with_tail_marker(payload_messages)
        if system:
            payload["system"] = [
                {"type": "text", "text": system, "cache_control": _EPHEMERAL}
            ]
        if tools:
            payload["tools"] = [
                {
                    "name": tool["name"],
                    "description": tool.get("description", ""),
                    "input_schema": tool.get("parameters") or {"type": "object", "properties": {}},
                }
                for tool in tools
            ]
            payload["tools"][-1]["cache_control"] = _EPHEMERAL
        return apply_anthropic(payload, settings)

    async def _stream_once(
        self,
        model_name: str,
        messages: List[Message],
        tools: Optional[List[Dict[str, Any]]] = None,
        max_output_tokens: Optional[int] = None,
        reasoning_effort: Optional[str] = None,
        settings: Optional[ModelSettings] = None,
    ) -> AsyncGenerator[StreamEvent, None]:
        payload = self._build_stream_payload(
            model_name,
            messages,
            tools,
            max_output_tokens=max_output_tokens,
            reasoning_effort=reasoning_effort,
            settings=settings,
        )
        parser = _AnthropicStreamParser(self._request_digest(messages, tools))
        async with self._client.stream(
            "POST",
            f"{self.base_url}/v1/messages",
            json=payload,
            headers=self._headers,
            timeout=60.0,
        ) as response:
            response.raise_for_status()
            async for data in iter_sse_json(response):
                for event in parser.feed(data):
                    yield event
        for event in parser.finish():
            yield event

    @property
    def _headers(self) -> Dict[str, str]:
        headers = {
            "anthropic-version": self.api_version,
            "Accept": "text/event-stream",
            "Content-Type": "application/json",
        }
        if self.use_bearer:
            headers["Authorization"] = f"Bearer {self.api_key}"
        else:
            headers["x-api-key"] = self.api_key
        headers.update(self.extra_headers)
        return headers

    def _seed(self, messages: List[Message], tools: Optional[List[Dict[str, Any]]]) -> "hashlib._Hash":
        system = [message.content for message in messages if message.role == "system"]
        return _hashed(hashlib.sha256(), [self.base_url, system, tools or []])

    def _request_digest(self, messages: List[Message], tools: Optional[List[Dict[str, Any]]]) -> str:
        return self._messages_payload(messages, self._seed(messages, tools))[2]

    @classmethod
    def _messages_payload(
        cls, messages: List[Message], prefix: "hashlib._Hash"
    ) -> tuple[str, List[Dict[str, Any]], str]:
        """Build the request messages and a digest of everything they contain.

        A thinking block is replayed only while the digest of what precedes it
        still matches the request that produced it.
        """
        system_chunks: List[str] = []
        items: List[Dict[str, Any]] = []
        pending_tool_results: List[Dict[str, Any]] = []

        def append(role: str, content: Content) -> None:
            _hashed(prefix, [role, content])
            cls._append_role(items, role, content)

        def flush() -> None:
            if pending_tool_results:
                append("user", list(pending_tool_results))
                pending_tool_results.clear()

        for message in messages:
            if message.role == "system":
                flush()
                if isinstance(message.content, str) and message.content:
                    system_chunks.append(message.content)
                continue
            if message.role == "tool":
                pending_tool_results.append(cls._tool_result_block(message))
                continue
            flush()
            if message.role == "assistant":
                content = to_anthropic_blocks(message.content)
                tool_uses = _assistant_tool_uses(message)
                content.extend(tool_uses)
                if content:
                    for index, block in _replayable_thinking(message, prefix.hexdigest()):
                        content.insert(index, block)
                    append("assistant", content)
                pending_tool_results.extend(_missing_tool_results(cls, messages, tool_uses))
                continue
            append("user", to_anthropic_blocks(message.content))
        flush()
        return "\n\n".join(system_chunks), items, prefix.hexdigest()

    @staticmethod
    def _tool_result_block(message: Message) -> Dict[str, Any]:
        return {
            "type": "tool_result",
            "tool_use_id": message.tool_call_id,
            "content": (
                message.content
                if isinstance(message.content, str)
                else to_anthropic_blocks(message.content)
            ),
        }

    @staticmethod
    def _has_tool_result(messages: List[Message], tool_use_id: Any) -> bool:
        expected = "" if tool_use_id is None else str(tool_use_id)
        return any(
            message.role == "tool"
            and message.tool_call_id is not None
            and str(message.tool_call_id) == expected
            for message in messages
        )

    @staticmethod
    def _append_role(items: List[Dict[str, Any]], role: str, content: Content) -> None:
        if items and items[-1]["role"] == role:
            items[-1]["content"] = AnthropicProvider._merge_content(
                items[-1]["content"],
                content,
            )
            return
        items.append({"role": role, "content": content})

    @staticmethod
    def _merge_content(left: Content, right: Content) -> List[Dict[str, Any]]:
        return AnthropicProvider._as_blocks(left) + AnthropicProvider._as_blocks(right)

    @staticmethod
    def _as_blocks(content: Content) -> List[Dict[str, Any]]:
        if isinstance(content, str):
            return [{"type": "text", "text": content}] if content else []
        return list(content)


class _AnthropicStreamParser:
    def __init__(self, prefix: str = "") -> None:
        self._prefix = prefix
        self._thinking: Dict[int, Dict[str, Any]] = {}
        self._usage: Dict[str, Any] = {}
        self._incomplete: Optional[str] = None
        self._ended = False

    def feed(self, data: Dict[str, Any]) -> List[StreamEvent]:
        event_type = data.get("type")
        if event_type == "message_start":
            self._usage.update((data.get("message") or {}).get("usage") or {})
            return []
        if event_type == "message_delta":
            stop_reason = (data.get("delta") or {}).get("stop_reason")
            self._ended = self._ended or bool(stop_reason)
            self._incomplete = _INCOMPLETE_REASONS.get(str(stop_reason), self._incomplete)
            self._usage.update(
                {
                    key: value
                    for key, value in (data.get("usage") or {}).items()
                    if value is not None
                }
            )
            return []
        if event_type == "message_stop":
            self._ended = True
            return []
        if event_type == "content_block_start":
            self._collect_thinking(data.get("index"), data.get("content_block") or {})
            return self._content_block_start(data)
        if event_type == "content_block_delta":
            self._collect_thinking(data.get("index"), data.get("delta") or {})
            return self._content_block_delta(data)
        return []

    def finish(self) -> List[StreamEvent]:
        events: List[StreamEvent] = []
        state = self._thinking_state()
        if state:
            events.append(StreamEvent(type="provider_state", provider_state=state))
        if self._usage:
            events.append(message_usage(self._usage))
        if self._incomplete:
            events.append(StreamEvent(type="incomplete", incomplete_reason=self._incomplete))
        if self._ended:
            events.append(StreamEvent(type="done", content_index=0))
        return events

    def _collect_thinking(self, index: Any, part: Dict[str, Any]) -> None:
        kind, position = part.get("type"), int(index or 0)
        if kind == "thinking":
            self._thinking[position] = {"type": kind, "thinking": part.get("thinking") or "",
                                        "signature": part.get("signature") or ""}
        elif kind == "redacted_thinking":
            self._thinking[position] = {"type": kind, "data": part.get("data") or ""}
        elif position in self._thinking and kind in ("thinking_delta", "signature_delta"):
            key = kind.removesuffix("_delta")
            self._thinking[position][key] += part.get(key) or ""

    def _thinking_state(self) -> Optional[Dict[str, Any]]:
        blocks = [
            [position, block] for position, block in sorted(self._thinking.items())
            if block.get("signature") or block.get("data")
        ]
        if not blocks:
            return None
        return {"anthropic_prefix": self._prefix, "anthropic_thinking": blocks}

    @staticmethod
    def _content_block_start(data: Dict[str, Any]) -> List[StreamEvent]:
        block = data.get("content_block") or {}
        if block.get("type") != "tool_use":
            return []
        return [
            StreamEvent(
                type="toolcall_start",
                content_index=int(data.get("index") or 0),
                tool_call_id=block.get("id"),
                tool_name=block.get("name"),
            )
        ]

    @staticmethod
    def _content_block_delta(data: Dict[str, Any]) -> List[StreamEvent]:
        delta = data.get("delta") or {}
        index = int(data.get("index") or 0)
        delta_type = delta.get("type")
        if delta_type == "text_delta":
            return [
                StreamEvent(
                    type="text_delta",
                    content_index=index,
                    delta=delta.get("text") or "",
                )
            ]
        if delta_type == "thinking_delta":
            return [
                StreamEvent(
                    type="reasoning_delta",
                    content_index=index,
                    delta=delta.get("thinking") or "",
                )
            ]
        if delta_type == "input_json_delta":
            return [
                StreamEvent(
                    type="toolcall_delta",
                    content_index=index,
                    delta=delta.get("partial_json") or "",
                )
            ]
        return []


def _with_tail_marker(messages: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Mark the end of the conversation for caching where the endpoint may not know the top-level field."""
    if not messages:
        return messages
    blocks = AnthropicProvider._as_blocks(messages[-1]["content"])
    if not blocks or blocks[-1].get("type") in ("thinking", "redacted_thinking"):
        return messages
    blocks[-1] = {**blocks[-1], "cache_control": _EPHEMERAL}
    return [*messages[:-1], {**messages[-1], "content": blocks}]


def _effort_value(model_name: str, requested: Optional[str]) -> Optional[str]:
    model = get_model("anthropic", model_name)
    if requested is None or model is None:
        return None
    return dict(model.thinking_level_map).get(requested)


def message_usage(usage: Dict[str, Any]) -> StreamEvent:
    cache_read = usage.get("cache_read_input_tokens")
    cache_write = usage.get("cache_creation_input_tokens")
    prompt_tokens = (usage.get("input_tokens") or 0) + (cache_read or 0) + (cache_write or 0)
    completion_tokens = usage.get("output_tokens") or 0
    return StreamEvent(
        type="usage",
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        total_tokens=prompt_tokens + completion_tokens,
        cache_read_tokens=cache_read,
        cache_write_tokens=cache_write,
        cache_write_1h_tokens=(usage.get("cache_creation") or {}).get("ephemeral_1h_input_tokens"),
    )


def _hashed(digest: "hashlib._Hash", value: Any) -> "hashlib._Hash":
    digest.update(json.dumps(value, sort_keys=True, separators=(",", ":"), default=str).encode())
    return digest


def _replayable_thinking(message: Message, prefix: str) -> List[tuple[int, Dict[str, Any]]]:
    state = message.provider_state or {}
    if (
        state.get("anthropic_prefix") != prefix
        or state.get("assistant_signature") != message.assistant_signature()
    ):
        return []
    return [(int(index), dict(block)) for index, block in state.get("anthropic_thinking") or []]


def _assistant_tool_uses(message: Message) -> List[Dict[str, Any]]:
    tool_uses: List[Dict[str, Any]] = []
    for tool_call in message.tool_calls or []:
        function = tool_call.get("function") or {}
        raw_args = function.get("arguments") or "{}"
        try:
            parsed = json.loads(raw_args) if isinstance(raw_args, str) else raw_args
        except json.JSONDecodeError:
            parsed = {}
        tool_uses.append(
            {
                "type": "tool_use",
                "id": tool_call.get("id"),
                "name": function.get("name"),
                "input": parsed if isinstance(parsed, dict) else {},
            }
        )
    return tool_uses


def _missing_tool_results(
    provider_cls: type[AnthropicProvider],
    messages: List[Message],
    tool_uses: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    missing: List[Dict[str, Any]] = []
    for tool_use in tool_uses:
        if not provider_cls._has_tool_result(messages, tool_use["id"]):
            missing.append(
                {
                    "type": "tool_result",
                    "tool_use_id": tool_use["id"],
                    "content": "No tool output was recorded for this function call.",
                    "is_error": True,
                }
            )
    return missing
