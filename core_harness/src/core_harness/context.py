from __future__ import annotations

import json
from collections import Counter
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Dict, Iterator, List, Mapping, Optional, Sequence

from core_ai.content import estimate_content_tokens, text_from_content
from core_ai.models.registry import context_limits
from core_ai.types import Message

CLEARED_TOOL_RESULT_MARK = "[tool result cleared:"
COMPACTED_CONTEXT_MARK = "[compacted earlier context]"
TURN_CONTEXT_MARK = "[turn context]"
COMPACTION_CONTINUATION = (
    "The user's messages above are word for word: what they ruled out still applies, and the summary says "
    "which requests are done. Continue from the messages below without redoing finished work."
)
ENVELOPE_TAG = "inbox-item"
DEFAULT_CONTEXT_LIMITS = context_limits()
_REF_KEYS = ("path", "file", "filename", "target", "query", "pattern", "command")
_ROLE_LABELS = {"system": "System", "user": "Messages", "assistant": "Assistant", "tool": "Tool results"}

EmitEvent = Callable[[str, Dict[str, Any]], Awaitable[None]]


@dataclass(frozen=True)
class ContextBucket:
    role: str
    label: str
    tokens: int
    count: int


@dataclass(frozen=True)
class ContextMessage:
    index: int
    role: str
    tokens: int
    sent_tokens: int
    stubbed: bool
    tool_name: Optional[str]
    preview: str


@dataclass(frozen=True)
class ContextReport:
    stored_tokens: int
    sent_tokens: int
    context_limit: Optional[int]
    message_count: int
    tool_result_count: int
    stubbed_result_count: int
    buckets: tuple[ContextBucket, ...]
    sent_buckets: tuple[ContextBucket, ...]
    messages: tuple[ContextMessage, ...]

    @property
    def utilization(self) -> Optional[float]:
        return min(self.stored_tokens / self.context_limit, 1.0) if self.context_limit else None


def estimate_text_tokens(text: str) -> int:
    return max(1, (len(text) + 3) // 4) if text else 0


def estimate_message_tokens(message: Message) -> int:
    tokens = estimate_content_tokens(message.content)
    if message.tool_calls:
        tokens += estimate_text_tokens(_tool_call_text(message.tool_calls))
    if message.tool_call_id:
        tokens += estimate_text_tokens(message.tool_call_id)
    return max(tokens, 1)


def _tool_call_text(tool_calls: List[Dict[str, Any]]) -> str:
    return json.dumps(tool_calls, default=str, separators=(",", ":"))


def estimate_prompt_tokens(messages: Sequence[Message]) -> int:
    return sum(map(estimate_message_tokens, messages))


def estimate_completion_tokens(assistant_text: str, *, tool_arguments_json: str = "") -> int:
    return estimate_text_tokens(assistant_text) + estimate_text_tokens(tool_arguments_json)


def message_size_breakdown(messages: Sequence[Message]) -> List[Dict[str, Any]]:
    return [
        {"index": index, "role": message.role, "tokens": estimate_message_tokens(message),
         **({"tool_call_id": message.tool_call_id} if message.tool_call_id else {})}
        for index, message in enumerate(messages)
    ]


def bound_tool_result(text: str, *, max_chars: Optional[int]) -> str:
    if max_chars is None or len(text) <= max_chars:
        return text
    details = f"{len(text) - max_chars:,} chars omitted"
    stamp = f"\n...[tool result truncated; {details}]...\n"
    if len(stamp) >= max_chars:
        return stamp[:max_chars]
    head = (max_chars - len(stamp)) * 2 // 5
    tail = max_chars - len(stamp) - head
    return text[:head] + stamp + (text[-tail:] if tail else "")


def normalize_tool_protocol(messages: Sequence[Message]) -> List[Message]:
    out: List[Message] = []
    index = 0
    while index < len(messages):
        message = messages[index]
        index += 1
        if message.role == "tool":
            continue
        if message.role != "assistant" or not message.tool_calls:
            out.append(message)
            continue
        expected = {str(call["id"]) for call in message.tool_calls if call.get("id") is not None}
        group, seen = [message], set()
        while index < len(messages) and messages[index].role == "tool":
            result_id = str(messages[index].tool_call_id) if messages[index].tool_call_id is not None else ""
            if result_id in expected and result_id not in seen:
                group.append(messages[index])
                seen.add(result_id)
            index += 1
        if expected and seen == expected:
            out.extend(group)
            order_tool_results(out)
    return out


def order_tool_results(messages: List[Message]) -> None:
    """Put the results at the end of ``messages`` in the order of their calls. They are saved as they finish."""
    start = _results_start(messages)
    if start is None:
        return
    position = {str(call.get("id")): index for index, call in enumerate(messages[start - 1].tool_calls or [])}
    messages[start:] = sorted(messages[start:], key=lambda message: position.get(str(message.tool_call_id), len(position)))


def open_call_ids(messages: Sequence[Message]) -> List[str]:
    """The calls of the last assistant message that have no result, when nothing follows its results."""
    start = _results_start(messages)
    if start is None:
        return []
    answered = {str(message.tool_call_id) for message in messages[start:]}
    return [str(call["id"]) for call in messages[start - 1].tool_calls or [] if str(call["id"]) not in answered]


def _results_start(messages: Sequence[Message]) -> Optional[int]:
    start = len(messages)
    while start and messages[start - 1].role == "tool":
        start -= 1
    return start if start and messages[start - 1].role == "assistant" and messages[start - 1].tool_calls else None


def with_turn_context(messages: List[Message], context: Optional[Mapping[str, str]]) -> List[Message]:
    """Append add-on context as its own message when it differs from the last one sent."""
    blocks = [text for text in (context or {}).values() if text]
    if not blocks:
        return messages
    note = "\n\n".join([TURN_CONTEXT_MARK, *blocks])
    latest = next((message.content for message in reversed(messages) if is_turn_context(message)), None)
    return messages if note == latest else [*messages, Message(role="user", content=note)]


def is_turn_context(message: Message) -> bool:
    return message.role == "user" and text_from_content(message.content).startswith(TURN_CONTEXT_MARK)


def build_context_report(messages: List[Message], *, context_limit: Optional[int] = None) -> ContextReport:
    names = _tool_names(messages)
    tokens: Counter[str] = Counter()
    counts: Counter[str] = Counter()
    entries = []
    for index, message in enumerate(messages):
        size = estimate_message_tokens(message)
        role = message.role if message.role in _ROLE_LABELS else "user"
        tokens[role] += size
        counts[role] += 1
        is_tool = message.role == "tool"
        entries.append(ContextMessage(
            index=index, role=message.role, tokens=size, sent_tokens=size,
            stubbed=is_tool and text_from_content(message.content).startswith(CLEARED_TOOL_RESULT_MARK),
            tool_name=names.get(str(message.tool_call_id or "")) if is_tool else None,
            preview=_short(text_from_content(message.content), 72, 69),
        ))
    buckets = tuple(ContextBucket(role, label, tokens[role], counts[role]) for role, label in _ROLE_LABELS.items())
    total = sum(tokens.values())
    return ContextReport(
        stored_tokens=total, sent_tokens=total, context_limit=context_limit, message_count=len(messages),
        tool_result_count=counts["tool"], stubbed_result_count=sum(entry.stubbed for entry in entries),
        buckets=buckets, sent_buckets=buckets, messages=tuple(entries),
    )


def _call_name(call: Dict[str, Any]) -> str:
    function = call.get("function")
    name = function.get("name") if isinstance(function, dict) else None
    return str(name or (call.get("name") if isinstance(call.get("name"), str) else None) or "tool")


def _call_arguments(call: Dict[str, Any]) -> Dict[str, Any]:
    function = call.get("function")
    raw = function.get("arguments") if isinstance(function, dict) else call.get("arguments")
    if isinstance(raw, str) and raw.strip():
        try:
            raw = json.loads(raw)
        except json.JSONDecodeError:
            return {}
    return raw if isinstance(raw, dict) else {}


def _short(text: str, limit: int, keep: Optional[int] = None) -> str:
    text = " ".join(text.split())
    return text[: limit - 1 if keep is None else keep] + "…" if len(text) > limit else text


def _tool_ref(call: Dict[str, Any]) -> str:
    arguments = _call_arguments(call)
    for key in _REF_KEYS:
        value = arguments.get(key)
        if isinstance(value, str) and value.strip():
            return f"{_call_name(call)} {key}={_short(value, 80)}"
    return _call_name(call)


def _calls(messages: Sequence[Message]) -> Iterator[tuple[str, Dict[str, Any]]]:
    for message in messages:
        if message.role == "assistant" and message.tool_calls:
            for call in message.tool_calls:
                if call.get("id") is not None:
                    yield str(call["id"]), call


def _tool_names(messages: Sequence[Message]) -> Dict[str, str]:
    return {call_id: _call_name(call) for call_id, call in _calls(messages)}


def _tool_refs(messages: Sequence[Message]) -> Dict[str, str]:
    return {call_id: _tool_ref(call) for call_id, call in _calls(messages)}
