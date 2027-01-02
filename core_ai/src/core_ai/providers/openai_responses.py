from __future__ import annotations

import hashlib
import json
from typing import Any, Dict, List, Optional

from core_ai.content import (
    split_text_and_images,
    text_from_content,
    to_openai_responses_content,
)
from core_ai.providers.http import STREAM_END
from core_ai.types import Message, StreamEvent

_MISSING_TOOL_OUTPUT = "No tool output was recorded for this function call."
_REPLAYABLE_TYPES = {"reasoning", "message", "function_call"}


def prompt_cache_key(
    model_name: str,
    messages: List[Message],
    tools: Optional[List[Dict[str, Any]]],
) -> str:
    prefix = {
        "model": model_name,
        "system": [message.content for message in messages if message.role == "system"],
        "tools": tools or [],
    }
    digest = hashlib.sha256(
        json.dumps(prefix, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    return f"symphony-{digest[:32]}"


def replay_scope(
    base_url: str,
    account_id: Optional[str],
    cache_key: str,
    effort: Optional[str],
) -> str:
    payload = [base_url, account_id, cache_key, effort]
    return hashlib.sha256(json.dumps(payload).encode()).hexdigest()


def responses_payload(
    model_name: str,
    messages: List[Message],
    *,
    tools: Optional[List[Dict[str, Any]]] = None,
    max_output_tokens: Optional[int] = None,
    is_reasoning: bool = False,
    reasoning_effort: Optional[str] = None,
    codex: bool = False,
    scope: Optional[str] = None,
    cache_key: Optional[str] = None,
) -> tuple[Dict[str, Any], List[Dict[str, Any]]]:
    input_items, instructions = responses_input(
        messages, codex=codex, replay_scope=scope
    )
    payload: Dict[str, Any] = {
        "model": model_name,
        "stream": True,
        "input": input_items,
    }
    if codex:
        payload["store"] = False
        if instructions:
            payload["instructions"] = instructions
    if scope:
        payload["include"] = ["reasoning.encrypted_content"]
    if is_reasoning:
        reasoning: Dict[str, Any] = {"summary": "detailed"}
        if reasoning_effort is not None:
            reasoning["effort"] = reasoning_effort
        payload["reasoning"] = reasoning
    if max_output_tokens is not None and not codex:
        payload["max_output_tokens"] = max_output_tokens
    if tools:
        payload["tools"] = [{"type": "function", "strict": False, **tool} for tool in tools]
    if cache_key is not None:
        payload["prompt_cache_key"] = cache_key
    return payload, input_items


def responses_input(
    messages: List[Message],
    *,
    codex: bool = False,
    replay_scope: Optional[str] = None,
) -> tuple[List[Dict[str, Any]], str]:
    items: List[Dict[str, Any]] = []
    result_ids = _tool_result_ids(messages)
    pending_images: List[Dict[str, Any]] = []
    instructions_parts: List[str] = []
    prefix = hashlib.sha256()
    hashed_items = 0

    if codex:
        # GPT-6.2+ bills top-level ``instructions`` at the uncached input rate on every
        # request. Reusable instructions belong in a developer message at the start of
        # ``input``, where they are part of the cached prefix. Seed the item first so the
        # replay digest counts it exactly as it is sent.
        for message in messages:
            if message.role == "system":
                text = text_from_content(message.content)
                if text:
                    instructions_parts.append(text)
        if instructions_parts:
            items.append(_responses_message(
                "developer", _responses_content("\n\n".join(instructions_parts), "developer", codex), codex))

    for message in messages:
        if codex and message.role == "system":
            continue
        if message.role == "tool":
            text, images = split_text_and_images(message.content)
            items.append(
                {
                    "type": "function_call_output",
                    "call_id": message.tool_call_id,
                    "output": text,
                }
            )
            pending_images.extend(images)
            continue
        _flush_responses_images(items, pending_images, codex)
        if replay_scope and message.role == "assistant":
            prefix_hex, hashed_items = _update_prefix_digest(prefix, items, hashed_items)
            replayed = _replayed_assistant_items(message, replay_scope, prefix_hex, result_ids)
            if replayed is not None:
                items.extend(replayed)
                continue
        if message.content:
            content = _responses_content(message.content, message.role, codex)
            if content:
                items.append(_responses_message(message.role, content, codex))
        items.extend(_responses_tool_call_items(message, result_ids))
    _flush_responses_images(items, pending_images, codex)
    if codex:
        return items, ""
    return items, "\n\n".join(instructions_parts)


class _ResponsesStreamParser:
    def __init__(
        self,
        *,
        replay_scope: Optional[str] = None,
        input_items: Optional[List[Dict[str, Any]]] = None,
    ):
        self._ended = False
        self._replay_scope = replay_scope
        self._input_items = input_items or []
        self._tool_indexes: Dict[str, int] = {}
        self._tool_ids: Dict[str, str] = {}
        self._tool_names: Dict[str, str] = {}

    def feed(self, data: Dict[str, Any]) -> List[StreamEvent]:
        event_type = data.get("type")
        if event_type == "response.reasoning_summary_text.delta":
            return [
                StreamEvent(
                    type="reasoning_delta",
                    content_index=data.get("summary_index", 0),
                    delta=data.get("delta", ""),
                )
            ]
        if event_type == "response.output_text.delta":
            return [
                StreamEvent(
                    type="text_delta",
                    content_index=data.get("content_index", 0),
                    delta=data.get("delta", ""),
                )
            ]
        if event_type == "response.output_item.added":
            return self._output_item_added(data)
        if event_type == "response.function_call_arguments.delta":
            return self._function_call_arguments_delta(data)
        if event_type == "response.function_call_arguments.done":
            return self._function_call_arguments_done(data)
        if event_type == "response.output_item.done":
            return self._output_item_done(data)
        if event_type in {"response.failed", "error"}:
            error = data.get("error") or (data.get("response") or {}).get("error") or {}
            message = error.get("message") if isinstance(error, dict) else str(error)
            raise RuntimeError(str(message or "OpenAI Responses stream failed"))
        if data == STREAM_END:
            self._ended = True
            return []
        if event_type in {"response.completed", "response.incomplete"}:
            self._ended = True
            return self._completed(str(event_type), data)
        return []

    def finish(self) -> List[StreamEvent]:
        return [StreamEvent(type="done", content_index=0)] if self._ended else []

    def _output_item_added(self, data: Dict[str, Any]) -> List[StreamEvent]:
        item = data.get("item") or {}
        if item.get("type") != "function_call":
            return []
        item_id = str(item.get("id") or "")
        index = int(data.get("output_index", 0))
        self._tool_indexes[item_id] = index
        self._tool_ids[item_id] = str(item.get("call_id") or item_id)
        self._tool_names[item_id] = str(item.get("name") or "")
        return [
            StreamEvent(
                type="toolcall_start",
                content_index=index,
                tool_call_id=self._tool_ids[item_id],
                tool_name=item.get("name"),
            )
        ]

    def _function_call_arguments_delta(self, data: Dict[str, Any]) -> List[StreamEvent]:
        item_id = str(data.get("item_id") or "")
        return [
            StreamEvent(
                type="toolcall_delta",
                content_index=self._tool_indexes.get(item_id, int(data.get("output_index", 0))),
                tool_call_id=self._tool_ids.get(item_id),
                delta=data.get("delta", ""),
            )
        ]

    def _function_call_arguments_done(self, data: Dict[str, Any]) -> List[StreamEvent]:
        item_id = str(data.get("item_id") or "")
        arguments = data.get("arguments")
        if not isinstance(arguments, str):
            return []
        return [
            StreamEvent(
                type="toolcall_arguments",
                content_index=self._tool_indexes.get(item_id, int(data.get("output_index", 0))),
                tool_call_id=self._tool_ids.get(item_id),
                delta=arguments,
            )
        ]

    def _output_item_done(self, data: Dict[str, Any]) -> List[StreamEvent]:
        item = data.get("item") or {}
        if item.get("type") != "function_call":
            return []
        events: List[StreamEvent] = []
        item_id = str(item.get("id") or "")
        if item_id not in self._tool_indexes:
            index = int(data.get("output_index", 0))
            self._tool_indexes[item_id] = index
            self._tool_ids[item_id] = str(item.get("call_id") or item_id)
            self._tool_names[item_id] = str(item.get("name") or "")
            events.append(
                StreamEvent(
                    type="toolcall_start",
                    content_index=index,
                    tool_call_id=self._tool_ids[item_id],
                    tool_name=self._tool_names[item_id],
                )
            )
        arguments = item.get("arguments")
        if isinstance(arguments, str):
            events.append(
                StreamEvent(
                    type="toolcall_arguments",
                    content_index=self._tool_indexes[item_id],
                    tool_call_id=self._tool_ids[item_id],
                    delta=arguments,
                )
            )
        return events

    def _completed(self, event_type: str, data: Dict[str, Any]) -> List[StreamEvent]:
        events: List[StreamEvent] = []
        result = data.get("response") or {}
        output = result.get("output")
        if (
            self._replay_scope
            and event_type == "response.completed"
            and _is_replayable_output(output)
        ):
            events.append(
                StreamEvent(
                    type="provider_state",
                    provider_state={
                        "scope": self._replay_scope,
                        "prefix": _input_digest(self._input_items),
                        "items": output,
                    },
                )
            )
        usage = result.get("usage") or {}
        details = usage.get("output_tokens_details") or {}
        input_details = usage.get("input_tokens_details") or {}
        events.append(
            StreamEvent(
                type="usage",
                prompt_tokens=usage.get("input_tokens"),
                cache_read_tokens=input_details.get("cached_tokens"),
                cache_write_tokens=input_details.get("cache_write_tokens"),
                completion_tokens=usage.get("output_tokens"),
                reasoning_tokens=details.get("reasoning_tokens"),
                total_tokens=usage.get("total_tokens"),
            )
        )
        if event_type == "response.incomplete":
            reason = (result.get("incomplete_details") or {}).get("reason")
            events.append(
                StreamEvent(
                    type="incomplete",
                    incomplete_reason=str(reason) if reason else None,
                )
            )
        return events


def _is_replayable_output(output: Any) -> bool:
    return (
        isinstance(output, list)
        and bool(output)
        and all(
            isinstance(item, dict) and item.get("type") in _REPLAYABLE_TYPES
            for item in output
        )
    )


def _responses_content(body: Any, role: str, codex: bool) -> Any:
    return to_openai_responses_content(body, role=role, typed_parts=codex)


def _responses_message(role: str, content: Any, codex: bool) -> Dict[str, Any]:
    item: Dict[str, Any] = {"role": role, "content": content}
    if codex:
        item["type"] = "message"
    return item


def _flush_responses_images(
    items: List[Dict[str, Any]],
    pending_images: List[Dict[str, Any]],
    codex: bool,
) -> None:
    if not pending_images:
        return
    items.append(
        _responses_message("user", _responses_content(list(pending_images), "user", codex), codex)
    )
    pending_images.clear()


def _update_prefix_digest(
    prefix: Any,
    items: List[Dict[str, Any]],
    hashed_items: int,
) -> tuple[str, int]:
    for item in items[hashed_items:]:
        _hash_input_item(prefix, item)
    return prefix.hexdigest(), len(items)


def _replayed_assistant_items(
    message: Message,
    scope: str,
    prefix_hex: str,
    result_ids: set[str],
) -> Optional[List[Dict[str, Any]]]:
    state = message.provider_state or {}
    if (
        state.get("scope") != scope
        or state.get("assistant_signature") != message.assistant_signature()
        or state.get("prefix") != prefix_hex
        or not isinstance(state.get("items"), list)
        or not all(
            isinstance(item, dict) and item.get("type") in _REPLAYABLE_TYPES
            for item in state["items"]
        )
    ):
        return None
    output = state["items"]
    recorded = [call.get("id") for call in message.tool_calls or []]
    returned = [item.get("call_id") for item in output if item.get("type") == "function_call"]
    if recorded != returned:
        return None
    replayed = list(output)
    for call_id in recorded:
        missing = _missing_responses_output(result_ids, call_id)
        if missing is not None:
            replayed.append(missing)
    return replayed


def _responses_tool_call_items(
    message: Message,
    result_ids: set[str],
) -> List[Dict[str, Any]]:
    items: List[Dict[str, Any]] = []
    for tool_call in message.tool_calls or []:
        function = tool_call.get("function") or {}
        items.append(
            {
                "type": "function_call",
                "call_id": tool_call.get("id"),
                "name": function.get("name"),
                "arguments": function.get("arguments", "{}"),
            }
        )
        missing = _missing_responses_output(result_ids, tool_call.get("id"))
        if missing is not None:
            items.append(missing)
    return items


def _missing_responses_output(
    result_ids: set[str],
    call_id: Any,
) -> Optional[Dict[str, Any]]:
    if call_id is None or str(call_id) in result_ids:
        return None
    return {
        "type": "function_call_output",
        "call_id": str(call_id),
        "output": _MISSING_TOOL_OUTPUT,
    }


def _tool_result_ids(messages: List[Message]) -> set[str]:
    return {
        str(message.tool_call_id)
        for message in messages
        if message.role == "tool" and message.tool_call_id is not None
    }


def _hash_input_item(digest: Any, item: Dict[str, Any]) -> None:
    digest.update(json.dumps(item, sort_keys=True, separators=(",", ":")).encode())
    digest.update(b"\n")


def _input_digest(items: List[Dict[str, Any]]) -> str:
    digest = hashlib.sha256()
    for item in items:
        _hash_input_item(digest, item)
    return digest.hexdigest()
