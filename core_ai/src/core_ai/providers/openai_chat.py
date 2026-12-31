from __future__ import annotations

import hashlib
import json
from typing import Any, Dict, List, Optional

from core_ai.content import split_text_and_images, to_openai_chat_content
from core_ai.providers.http import STREAM_END
from core_ai.types import Message, StreamEvent

_MISSING_TOOL_OUTPUT = "No tool output was recorded for this function call."
_REASONING_TEXT_FIELDS = {"reasoning.text": "text", "reasoning.summary": "summary"}


def reasoning_replay_scope(base_url: str, model_name: str) -> str:
    return hashlib.sha256(json.dumps(["chat", base_url, model_name]).encode()).hexdigest()


def chat_payload(
    model_name: str,
    messages: List[Message],
    *,
    tools: Optional[List[Dict[str, Any]]] = None,
    max_output_tokens: Optional[int] = None,
    max_tokens_field: str = "max_completion_tokens",
    include_stream_options: bool = True,
    reasoning_effort: Optional[str] = None,
    cache_key: Optional[str] = None,
    cache_options: Optional[Dict[str, Any]] = None,
    reasoning_scope: Optional[str] = None,
) -> Dict[str, Any]:
    payload: Dict[str, Any] = {
        "model": model_name,
        "stream": True,
        "messages": chat_messages(messages, reasoning_scope),
    }
    if include_stream_options:
        payload["stream_options"] = {"include_usage": True}
    if tools:
        payload["tools"] = [{"type": "function", "function": tool} for tool in tools]
    if max_output_tokens is not None:
        payload[max_tokens_field] = max_output_tokens
    if reasoning_effort is not None:
        payload["reasoning_effort"] = reasoning_effort
    if cache_key is not None:
        payload["prompt_cache_key"] = cache_key
    if cache_options:
        payload.update(cache_options)
    return payload


def chat_messages(
    messages: List[Message],
    reasoning_scope: Optional[str] = None,
) -> List[Dict[str, Any]]:
    items: List[Dict[str, Any]] = []
    result_ids = _tool_result_ids(messages)
    pending_images: List[Dict[str, Any]] = []

    for message in messages:
        if message.role == "tool":
            text, images = split_text_and_images(message.content)
            formatted: Dict[str, Any] = {"role": "tool", "content": text}
            if message.tool_call_id:
                formatted["tool_call_id"] = message.tool_call_id
            items.append(formatted)
            pending_images.extend(images)
            continue
        _flush_chat_images(items, pending_images)
        formatted = {
            "role": message.role,
            "content": to_openai_chat_content(message.content),
        }
        if message.tool_call_id:
            formatted["tool_call_id"] = message.tool_call_id
        if message.tool_calls:
            formatted["tool_calls"] = message.tool_calls
        reasoning_details = _replayed_reasoning(message, reasoning_scope)
        if reasoning_details:
            formatted["reasoning_details"] = reasoning_details
        items.append(formatted)
        items.extend(_missing_chat_tool_messages(result_ids, message))
    _flush_chat_images(items, pending_images)
    return items


_INCOMPLETE_REASONS = {"length": "max_output_tokens", "content_filter": "content_filter"}


class _ChatStreamParser:
    def __init__(self, reasoning_scope: Optional[str] = None) -> None:
        self._reasoning_scope = reasoning_scope
        self._reasoning_details: List[Dict[str, Any]] = []
        self._ended = False

    def feed(self, data: Dict[str, Any]) -> List[StreamEvent]:
        self._ended = self._ended or data == STREAM_END
        events: List[StreamEvent] = []
        usage = data.get("usage")
        if usage:
            events.append(self._usage_event(usage))
        choices = data.get("choices")
        if choices:
            events.extend(self._choice_events(choices[0]))
        return events

    def finish(self) -> List[StreamEvent]:
        done = [StreamEvent(type="done", content_index=0)] if self._ended else []
        if self._reasoning_scope is None or not self._reasoning_details:
            return done
        state = {"scope": self._reasoning_scope, "reasoning_details": self._reasoning_details}
        return [StreamEvent(type="provider_state", provider_state=state), *done]

    @staticmethod
    def _usage_event(usage: Dict[str, Any]) -> StreamEvent:
        details = usage.get("completion_tokens_details") or {}
        reasoning_tokens = (
            details.get("reasoning_tokens")
            or details.get("thinking_tokens")
            or usage.get("reasoning_tokens")
            or usage.get("thinking_tokens")
        )
        prompt_details = usage.get("prompt_tokens_details") or {}
        cache_read = prompt_details.get("cached_tokens")
        if cache_read is None:
            cache_read = usage.get("prompt_cache_hit_tokens")
        return StreamEvent(
            type="usage",
            prompt_tokens=usage.get("prompt_tokens"),
            cache_read_tokens=cache_read,
            cache_write_tokens=prompt_details.get("cache_write_tokens"),
            completion_tokens=_billed_output(usage, reasoning_tokens or 0),
            reasoning_tokens=reasoning_tokens,
            total_tokens=usage.get("total_tokens"),
        )

    def _choice_events(self, choice: Dict[str, Any]) -> List[StreamEvent]:
        events: List[StreamEvent] = []
        delta = choice.get("delta", {})
        index = choice.get("index", 0)
        for detail in delta.get("reasoning_details") or []:
            _append_reasoning_detail(self._reasoning_details, detail)
        reasoning = delta.get("reasoning_content")
        if reasoning is None:
            reasoning = delta.get("thinking")
        if reasoning is None:
            reasoning = delta.get("reasoning")
        if reasoning is not None:
            events.append(
                StreamEvent(type="reasoning_delta", content_index=index, delta=reasoning)
            )
        if delta.get("content") is not None:
            events.append(
                StreamEvent(type="text_delta", content_index=index, delta=delta["content"])
            )
        for tool_call in delta.get("tool_calls", []):
            events.extend(self._tool_call_events(tool_call))
        self._ended = self._ended or bool(choice.get("finish_reason"))
        incomplete = _INCOMPLETE_REASONS.get(str(choice.get("finish_reason")))
        if incomplete:
            events.append(StreamEvent(type="incomplete", incomplete_reason=incomplete))
        return events

    @staticmethod
    def _tool_call_events(tool_call: Dict[str, Any]) -> List[StreamEvent]:
        events: List[StreamEvent] = []
        tool_index = tool_call.get("index", 0)
        function = tool_call.get("function", {})
        if "name" in function:
            events.append(
                StreamEvent(
                    type="toolcall_start",
                    content_index=tool_index,
                    tool_call_id=tool_call.get("id"),
                    tool_name=function["name"],
                )
            )
        if "arguments" in function:
            events.append(
                StreamEvent(
                    type="toolcall_delta",
                    content_index=tool_index,
                    delta=function["arguments"],
                )
            )
        return events


def _append_reasoning_detail(details: List[Dict[str, Any]], detail: Dict[str, Any]) -> None:
    field = _REASONING_TEXT_FIELDS.get(str(detail.get("type")))
    last = details[-1] if details else {}
    if field is None or any(last.get(key) != detail.get(key) for key in ("type", "index")):
        details.append(dict(detail))
        return
    text = (last.get(field) or "") + (detail.get(field) or "")
    last.update({key: value for key, value in detail.items() if value is not None})
    last[field] = text


def _replayed_reasoning(message: Message, scope: Optional[str]) -> Optional[List[Dict[str, Any]]]:
    state = message.provider_state or {}
    if (
        scope is None
        or state.get("scope") != scope
        or state.get("assistant_signature") != message.assistant_signature()
    ):
        return None
    return state.get("reasoning_details")


def _flush_chat_images(
    items: List[Dict[str, Any]],
    pending_images: List[Dict[str, Any]],
) -> None:
    if not pending_images:
        return
    items.append({"role": "user", "content": to_openai_chat_content(list(pending_images))})
    pending_images.clear()


def _missing_chat_tool_messages(
    result_ids: set[str],
    message: Message,
) -> List[Dict[str, Any]]:
    missing: List[Dict[str, Any]] = []
    for tool_call in message.tool_calls or []:
        call_id = tool_call.get("id")
        if call_id is None or str(call_id) in result_ids:
            continue
        missing.append(
            {
                "role": "tool",
                "tool_call_id": str(call_id),
                "content": _MISSING_TOOL_OUTPUT,
            }
        )
    return missing


def _tool_result_ids(messages: List[Message]) -> set[str]:
    return {
        str(message.tool_call_id)
        for message in messages
        if message.role == "tool" and message.tool_call_id is not None
    }


def _billed_output(usage: Dict[str, Any], reasoning_tokens: int) -> Optional[int]:
    completion = usage.get("completion_tokens")
    with_reasoning = (completion or 0) + reasoning_tokens
    counted_beside = usage.get("total_tokens") == (usage.get("prompt_tokens") or 0) + with_reasoning
    return with_reasoning if reasoning_tokens and counted_beside else completion
