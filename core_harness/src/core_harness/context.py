"""The context window: token estimates, result bounding, compaction, and reports."""

from __future__ import annotations

import json
import time
from collections import Counter
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Dict, List, Mapping, Optional, Protocol, Sequence

from core_ai.content import estimate_content_tokens, text_from_content
from core_ai.models.registry import context_limits, get_model
from core_ai.types import Content, Message

from core_harness.events import with_ended
from core_harness.types import ToolCall

CLEARED_TOOL_RESULT_MARK = "[tool result cleared:"
COMPACTED_CONTEXT_MARK = "[compacted earlier context]"
COMPACTION_CONTINUATION = (
    "Continue from the messages below. Do not re-fetch already observed "
    "paths unless they changed. Do not ask the user to repeat dropped work."
)
DEFAULT_CONTEXT_LIMITS = context_limits()
_REF_KEYS = ("path", "file", "filename", "target", "query", "pattern", "command")

EmitEvent = Callable[[str, Dict[str, Any]], Awaitable[None]]

# --- token estimates ----------------------------------------------------------------


def estimate_text_tokens(text: str) -> int:
    """Rough chars/4 estimate, used when the provider reports no usage."""
    return max(1, (len(text) + 3) // 4) if text else 0


def estimate_message_tokens(message: Message) -> int:
    tokens = estimate_content_tokens(message.content)
    if message.tool_calls:
        tokens += estimate_text_tokens(json.dumps(message.tool_calls, default=str))
    if message.tool_call_id:
        tokens += estimate_text_tokens(message.tool_call_id)
    return max(tokens, 1)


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
    """Cap a tool result at insert time, keeping a 40/60 head/tail split around a marker."""
    if max_chars is None or len(text) <= max_chars:
        return text
    details = f"{len(text) - max_chars:,} chars omitted"
    stamp = f"\n...[tool result truncated; {details} — already observed; do not re-run]...\n"
    if len(stamp) + 10 > max_chars:
        stamp = f"\n...[tool result truncated; {details}]...\n"
    if len(stamp) >= max_chars:
        return stamp[:max_chars]
    head = (max_chars - len(stamp)) * 2 // 5
    tail = max_chars - len(stamp) - head
    return text[:head] + stamp + (text[-tail:] if tail else "")


# --- tool-call protocol --------------------------------------------------------------


def normalize_tool_protocol(messages: Sequence[Message]) -> List[Message]:
    """Drop orphan tool results and assistant tool calls whose results are incomplete.

    Ids are compared as strings: persisted conversations may hold integers.
    """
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
    return out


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
    """Collapse whitespace; past ``limit`` chars keep ``keep`` (default ``limit - 1``) and add an ellipsis."""
    text = " ".join(text.split())
    return text[: limit - 1 if keep is None else keep] + "…" if len(text) > limit else text


def _tool_ref(call: Dict[str, Any]) -> str:
    """``name key=value`` for the first identifying argument, e.g. ``read_file path=a.py``."""
    arguments = _call_arguments(call)
    for key in _REF_KEYS:
        value = arguments.get(key)
        if isinstance(value, str) and value.strip():
            return f"{_call_name(call)} {key}={_short(value, 80)}"
    return _call_name(call)


def _calls(messages: Sequence[Message]):
    for message in messages:
        if message.role == "assistant" and message.tool_calls:
            for call in message.tool_calls:
                if call.get("id") is not None:
                    yield str(call["id"]), call


def _tool_names(messages: Sequence[Message]) -> Dict[str, str]:
    return {call_id: _call_name(call) for call_id, call in _calls(messages)}


def _tool_refs(messages: Sequence[Message]) -> Dict[str, str]:
    return {call_id: _tool_ref(call) for call_id, call in _calls(messages)}


def _is_cleared_tool_result(content: Content) -> bool:
    return text_from_content(content).startswith(CLEARED_TOOL_RESULT_MARK)


def with_turn_context(messages: List[Message], context: Optional[Mapping[str, str]]) -> List[Message]:
    """The request for one model call, with add-on context as a user message before the latest ask.

    The system message is never touched, so the provider's prefix cache keeps
    hitting. ``messages`` itself (what is persisted and shown) is unchanged.
    """
    blocks = [text for text in (context or {}).values() if text]
    if not blocks:
        return messages
    note = Message(role="user", content="\n\n".join(blocks))
    for index in range(len(messages) - 1, -1, -1):
        message = messages[index]
        if message.role == "user" and not text_from_content(message.content).startswith(COMPACTED_CONTEXT_MARK):
            return [*messages[:index], note, *messages[index:]]
    start = 1 if messages and messages[0].role == "system" else 0
    return [*messages[:start], note, *messages[start:]]


# --- context report ------------------------------------------------------------------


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


_ROLE_LABELS = {"system": "System", "user": "Messages", "assistant": "Assistant", "tool": "Tool results"}


def build_context_report(messages: List[Message], *, context_limit: Optional[int] = None) -> ContextReport:
    """Per-role and per-message token estimates for the conversation sent to the model."""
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
            stubbed=is_tool and _is_cleared_tool_result(message.content),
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


# --- compaction policy ------------------------------------------------------------------


class Compactor(Protocol):
    async def compact(self, messages: List[Message], *, turn: int, context_limit: Optional[int],
                      tokens_used: int, context_left: Optional[int]) -> List[Message]:
        """Return a shorter message list that still carries the task."""


def compaction_header(dropped_messages: int, *, tokens: int) -> List[str]:
    return [COMPACTED_CONTEXT_MARK, f"Dropped {dropped_messages} earlier message(s) (~{tokens:,} tokens)."]


def dropped_turn_facts(turns: Sequence[Sequence[Message]]) -> List[str]:
    """Deterministic facts about dropped turns: what the user asked, tools used, paths seen."""
    flat = [message for turn in turns for message in turn]
    names, refs = _tool_names(flat), _tool_refs(flat)
    asks = [_short(text_from_content(m.content), 120, 117) for m in flat if m.role == "user"]
    asks = [ask for ask in asks if ask and not ask.startswith(COMPACTED_CONTEXT_MARK)]
    results = [str(m.tool_call_id or "") for m in flat if m.role == "tool"]
    tools = Counter(names.get(call_id, "tool") for call_id in results)
    observed = list(dict.fromkeys(refs[call_id] for call_id in results if refs.get(call_id)))

    def listing(items: List[str], limit: int, fmt: Callable[[str], str] = str) -> str:
        more = f"; … ({len(items) - limit} more)" if len(items) > limit else ""
        return "; ".join(map(fmt, items[:limit])) + more

    lines = []
    if asks:
        lines.append("User asks: " + listing(asks, 6, lambda ask: f'"{ask}"'))
    if tools:
        lines.append("Tools used: " + ", ".join(f"{name}×{n}" if n > 1 else name for name, n in tools.items()))
    if observed:
        lines.append("Already observed: " + listing(observed, 10))
    return lines


def summarize_dropped_turns(turns: Sequence[Sequence[Message]], *, tokens: int) -> Message:
    lines = [*compaction_header(sum(map(len, turns)), tokens=tokens), *dropped_turn_facts(turns),
             COMPACTION_CONTINUATION]
    return Message(role="user", content="\n".join(lines))


def compaction_target(target_tokens: Optional[int], context_limit: Optional[int]) -> Optional[int]:
    """The token budget a compact aims for: a third of the window unless set."""
    if target_tokens is not None:
        return target_tokens
    return max(context_limit // 3, 1) if context_limit is not None else None


def _flatten(blocks: Sequence[Sequence[Message]]) -> List[Message]:
    return [message for block in blocks for message in block]


def _tool_count(blocks: Sequence[Sequence[Message]]) -> int:
    return sum(message.role == "tool" for message in _flatten(blocks))


@dataclass
class KeepDropPlan:
    """``leading`` is the system prompt plus the pinned first task; blocks keep tool groups whole."""

    leading: List[Message] = field(default_factory=list)
    dropped: List[List[Message]] = field(default_factory=list)
    kept: List[List[Message]] = field(default_factory=list)

    @property
    def dropped_messages(self) -> List[Message]:
        return _flatten(self.dropped)

    @property
    def dropped_tokens(self) -> int:
        return estimate_prompt_tokens(self.dropped_messages)

    def assemble(self, summary: Optional[Message]) -> List[Message]:
        middle = [summary] if summary is not None and self.dropped else []
        return self.leading + middle + _flatten(self.kept)

    def template_summary(self) -> Optional[Message]:
        return summarize_dropped_turns(self.dropped, tokens=self.dropped_tokens) if self.dropped else None


def _blocks(messages: Sequence[Message]) -> List[List[Message]]:
    """Split into atomic blocks: an assistant tool call stays with its results."""
    blocks: List[List[Message]] = []
    for message in messages:
        if message.role == "tool" and blocks and blocks[-1][0].role == "assistant" and blocks[-1][0].tool_calls:
            blocks[-1].append(message)
        else:
            blocks.append([message])
    return blocks


def _split_recent(blocks: List[List[Message]], keep_recent_tools: int) -> tuple[list, list]:
    """Keep the suffix holding the latest tool results (plus the user ask before it).

    Without any tools, keep the latest ``keep_recent_tools`` blocks.
    """
    total = _tool_count(blocks)
    if total == 0:
        split = max(len(blocks) - keep_recent_tools, 0)
        return blocks[:split], blocks[split:]
    wanted, seen = min(keep_recent_tools, total), 0
    for index in range(len(blocks) - 1, -1, -1):
        seen += _tool_count([blocks[index]])
        if seen >= wanted:
            if index > 0 and any(message.role == "user" for message in blocks[index - 1]):
                index -= 1
            return blocks[:index], blocks[index:]
    return [], blocks


def plan_keep_drop(messages: List[Message], *, keep_recent_tools: int, target_tokens: Optional[int] = None,
                   context_limit: Optional[int] = None) -> KeepDropPlan:
    """Keep the system prompt, the first real user ask, and the latest tool results; drop the rest.

    The token target is best effort: recent tool results are never dropped.
    """
    if keep_recent_tools < 1:
        raise ValueError("keep_recent_tools must be >= 1")
    valid = normalize_tool_protocol(messages)
    plan = KeepDropPlan(leading=valid[:1] if valid and valid[0].role == "system" else [])
    rest = valid[len(plan.leading):]
    if not rest:
        return plan
    first_user = next((m for m in rest if m.role == "user"
                       and not text_from_content(m.content).startswith(COMPACTED_CONTEXT_MARK)), None)
    if first_user is not None:
        plan.leading.append(first_user)
    remainder = [[m for m in block if m is not first_user] for block in _blocks(rest)]
    remainder = [block for block in remainder if block]
    plan.dropped, plan.kept = _split_recent(remainder, keep_recent_tools)
    target = compaction_target(target_tokens, context_limit)
    if _tool_count(remainder) == 0:
        while target is not None and len(plan.kept) > 1 and \
                estimate_prompt_tokens(plan.assemble(plan.template_summary())) > target:
            plan.dropped.append(plan.kept.pop(0))
    return plan


class KeepSystemRecentCompactor:
    """Apply ``plan_keep_drop`` and write a template summary; never calls a provider."""

    def __init__(self, keep_recent_tools: int = 32, target_tokens: Optional[int] = None) -> None:
        if keep_recent_tools < 1:
            raise ValueError("keep_recent_tools must be >= 1")
        if target_tokens is not None and target_tokens < 1:
            raise ValueError("target_tokens must be positive or None")
        self.keep_recent_tools, self.target_tokens = keep_recent_tools, target_tokens

    def plan(self, messages: List[Message], *, context_limit: Optional[int]) -> KeepDropPlan:
        return plan_keep_drop(messages, keep_recent_tools=self.keep_recent_tools,
                              target_tokens=self.target_tokens, context_limit=context_limit)

    async def compact(self, messages: List[Message], *, turn: int, context_limit: Optional[int],
                      tokens_used: int, context_left: Optional[int]) -> List[Message]:
        plan = self.plan(messages, context_limit=context_limit)
        return plan.assemble(plan.template_summary())


# --- per-harness context state ---------------------------------------------------------


class HarnessState:
    """Message transitions, context limits, and when to warn or compact."""

    def __init__(self, *, context_limits: Optional[Dict[str, int]] = None, context_warn_threshold: Optional[int] = None,
                 context_compact_ratio: Optional[float] = None, compactor: Optional[Compactor] = None,
                 context_target_tokens: Optional[int] = None) -> None:
        if context_target_tokens is not None and context_target_tokens < 1:
            raise ValueError("context_target_tokens must be positive or None")
        self.context_limits = {**DEFAULT_CONTEXT_LIMITS, **(context_limits or {})}
        self.context_warn_threshold = context_warn_threshold
        self.context_compact_ratio = context_compact_ratio
        self.compactor = compactor
        self.context_target_tokens = context_target_tokens

    def add_user_message(self, messages: List[Message], content: Content) -> None:
        messages.append(Message(role="user", content=content))

    def add_assistant_message(self, messages: List[Message], content: str,
                              tool_calls: Optional[List[ToolCall]] = None) -> None:
        calls = tool_calls or []
        messages.append(Message(
            role="assistant", content=content,
            tool_calls=[{"id": call.id, "type": "function",
                         "function": {"name": call.name, "arguments": json.dumps(call.arguments)}}
                        for call in calls] or None,
            tool_call_metadata={call.id: dict(call.metadata) for call in calls if call.metadata} or None,
        ))

    def add_tool_message(self, messages: List[Message], tool_call: ToolCall, content: Content) -> None:
        messages.append(Message(role="tool", content=content, tool_call_id=tool_call.id))

    def context_limit(self, model_id: str) -> Optional[int]:
        """Exact id, then bare model name, then the model catalog, then the longest known prefix."""
        name = model_id.split(":", 1)[-1]
        for key in (model_id, name):
            if key in self.context_limits:
                return self.context_limits[key]
        provider, separator, model = model_id.partition(":")
        known = get_model(provider, model) if separator else None
        if known is not None and known.context_limit is not None:
            return known.context_limit
        prefixes = sorted(self.context_limits.items(), key=lambda item: len(item[0]), reverse=True)
        return next((limit for prefix, limit in prefixes if name.startswith(f"{prefix}-")), None)

    def should_warn(self, context_left: Optional[int]) -> bool:
        return None not in (self.context_warn_threshold, context_left) and context_left <= self.context_warn_threshold

    def should_compact(self, estimated_tokens: Optional[int] = None, context_limit: Optional[int] = None) -> bool:
        return (self.compactor is not None and None not in (self.context_compact_ratio, context_limit, estimated_tokens)
                and estimated_tokens >= context_limit * self.context_compact_ratio)

    async def maybe_compact(self, messages: List[Message], *, turn: int, context_limit: Optional[int],
                            tokens_used: int, context_left: Optional[int], emit: EmitEvent) -> List[Message]:
        if not self.should_compact(tokens_used, context_limit):
            return messages
        return await self.compact(messages, turn=turn, context_limit=context_limit, tokens_used=tokens_used,
                                  context_left=context_left, emit=emit)

    async def compact(self, messages: List[Message], *, turn: int, context_limit: Optional[int], tokens_used: int,
                      context_left: Optional[int], emit: EmitEvent, manual: bool = False) -> List[Message]:
        """Run the compactor now between ``compaction_started``/``compaction_completed`` events."""
        if self.compactor is None:
            raise RuntimeError("no compactor is mounted on the harness state")
        flag = {"manual": True} if manual else {}
        before = {"message_count_before": len(messages), "estimated_tokens_before": estimate_prompt_tokens(messages)}
        started = time.monotonic()
        await emit("compaction_started", {"turn": turn, "message_count": len(messages), "tokens_used": tokens_used,
                                          "context_left": context_left, "ratio": self.context_compact_ratio, **flag})
        compacted = await self.compactor.compact(messages, turn=turn, context_limit=context_limit,
                                                 tokens_used=tokens_used, context_left=context_left)
        await emit("compaction_completed", with_ended({
            "turn": turn, "message_count_before": before["message_count_before"],
            "message_count_after": len(compacted), "estimated_tokens_before": before["estimated_tokens_before"],
            "estimated_tokens_after": estimate_prompt_tokens(compacted), "context_limit": context_limit, **flag,
        }, started))
        return compacted
