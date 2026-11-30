import json
from typing import Any, AsyncGenerator, Dict, List, Optional, Union

import httpx

from core_ai.content import to_anthropic_blocks
from core_ai.providers.base import BaseProvider
from core_ai.providers.connection_pool import provider_client
from core_ai.providers.http import (
    apply_refreshed_credentials,
    is_auth_failure,
    iter_sse_json,
    stream_with_retries,
)
from core_ai.types import Message, StreamEvent


DEFAULT_MAX_TOKENS = 8192
# A cache breakpoint caches the prompt up to and including its block.
_EPHEMERAL = {"type": "ephemeral"}
Content = Union[str, List[Dict[str, Any]]]


class AnthropicProvider(BaseProvider):
    """Anthropic Messages API streaming provider."""

    def __init__(
        self,
        api_key: str,
        base_url: str = "https://api.anthropic.com",
        transport: Optional[httpx.AsyncBaseTransport] = None,
        api_version: str = "2023-06-01",
        extra_headers: Optional[Dict[str, str]] = None,
        use_bearer: bool = False,
        credential_refresher: Optional[Any] = None,
    ):
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        # One client per provider, so back-to-back requests reuse a pooled
        # connection instead of a new TCP and TLS handshake each time.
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
    ) -> AsyncGenerator[StreamEvent, None]:
        del reasoning_effort, extra_headers

        async def attempt() -> AsyncGenerator[StreamEvent, None]:
            try:
                async for event in self._stream_once(
                    model_name,
                    messages,
                    tools,
                    max_output_tokens=max_output_tokens,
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
                ):
                    yield event

        async for event in stream_with_retries(attempt):
            yield event

    def _refresh_credentials(self) -> bool:
        refresher = self.credential_refresher
        if refresher is None:
            return False
        try:
            refreshed = refresher(self)
        except Exception:
            return False
        return apply_refreshed_credentials(self, refreshed)

    async def aclose(self) -> None:
        await self._client.aclose()

    async def _stream_once(
        self,
        model_name: str,
        messages: List[Message],
        tools: Optional[List[Dict[str, Any]]] = None,
        max_output_tokens: Optional[int] = None,
    ) -> AsyncGenerator[StreamEvent, None]:
        system, payload_messages = self._messages_payload(messages)
        payload: Dict[str, Any] = {
            "model": model_name,
            "max_tokens": max_output_tokens or DEFAULT_MAX_TOKENS,
            "stream": True,
            "messages": payload_messages,
        }
        # Native Messages API moves this breakpoint with each new turn.
        # Compatible gateways retain the existing explicit breakpoints.
        if self.base_url == "https://api.anthropic.com":
            payload["cache_control"] = _EPHEMERAL
        # Tools come before the system prompt in Anthropic's cache order, so
        # the breakpoint on the system block caches both. The one on the last
        # tool keeps the tools cached when the system prompt changes.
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

        async with self._client.stream(
            "POST",
            f"{self.base_url}/v1/messages",
            json=payload,
            headers=self._headers,
            timeout=60.0,
        ) as response:
            response.raise_for_status()
            # message_start carries the prompt counts and message_delta the
            # final output count; the harness reads one usage event per
            # message, so the two are reported together. message_delta's
            # input and cache counts may be null; a null keeps the earlier count.
            usage: Dict[str, Any] = {}
            async for data in iter_sse_json(response):
                event_type = data.get("type")
                if event_type == "message_start":
                    usage.update((data.get("message") or {}).get("usage") or {})
                    continue
                if event_type == "message_delta":
                    usage.update({key: value for key, value in (data.get("usage") or {}).items() if value is not None})
                    continue
                event = self._translate(data)
                if event is not None:
                    yield event
            if usage:
                yield message_usage(usage)
        yield StreamEvent(type="done", content_index=0)

    def _translate(self, data: Dict[str, Any]) -> Optional[StreamEvent]:
        event_type = data.get("type")
        if event_type == "content_block_start":
            block = data.get("content_block") or {}
            index = int(data.get("index") or 0)
            if block.get("type") == "tool_use":
                return StreamEvent(
                    type="toolcall_start",
                    content_index=index,
                    tool_call_id=block.get("id"),
                    tool_name=block.get("name"),
                )
            return None
        if event_type == "content_block_delta":
            delta = data.get("delta") or {}
            index = int(data.get("index") or 0)
            delta_type = delta.get("type")
            if delta_type == "text_delta":
                return StreamEvent(
                    type="text_delta",
                    content_index=index,
                    delta=delta.get("text") or "",
                )
            if delta_type == "thinking_delta":
                return StreamEvent(
                    type="reasoning_delta",
                    content_index=index,
                    delta=delta.get("thinking") or "",
                )
            if delta_type == "input_json_delta":
                return StreamEvent(
                    type="toolcall_delta",
                    content_index=index,
                    delta=delta.get("partial_json") or "",
                )
            return None
        return None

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

    @classmethod
    def _messages_payload(cls, messages: List[Message]) -> tuple[str, List[Dict[str, Any]]]:
        system_chunks: List[str] = []
        items: List[Dict[str, Any]] = []
        pending_tool_results: List[Dict[str, Any]] = []

        def flush_tool_results() -> None:
            if pending_tool_results:
                cls._append_role(items, "user", list(pending_tool_results))
                pending_tool_results.clear()

        for message in messages:
            if message.role == "system":
                flush_tool_results()
                if isinstance(message.content, str) and message.content:
                    system_chunks.append(message.content)
                continue
            if message.role == "tool":
                pending_tool_results.append(cls._tool_result_block(message))
                continue
            flush_tool_results()
            if message.role == "assistant":
                content: List[Dict[str, Any]] = to_anthropic_blocks(message.content)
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
                content.extend(tool_uses)
                if content:
                    cls._append_role(items, "assistant", content)
                # Messages API requires a tool_result for every tool_use before
                # the next model request. Inject one when history omitted it.
                for tool_use in tool_uses:
                    if not cls._has_tool_result(messages, tool_use["id"]):
                        pending_tool_results.append(
                            {
                                "type": "tool_result",
                                "tool_use_id": tool_use["id"],
                                "content": "No tool output was recorded for this function call.",
                                "is_error": True,
                            }
                        )
                continue
            cls._append_role(items, "user", to_anthropic_blocks(message.content))
        flush_tool_results()
        return "\n\n".join(system_chunks), items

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


def message_usage(usage: Dict[str, Any]) -> StreamEvent:
    """One usage event for a whole message from Anthropic's merged usage counts.

    ``input_tokens`` counts only the uncached part of the prompt, so cache
    reads and writes are added back to give the full prompt size.
    """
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
    )
