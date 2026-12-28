from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from typing import Callable, List, Optional, Protocol, Sequence

from core_ai.content import text_from_content
from core_ai.types import Message

from core_harness.context import (
    COMPACTED_CONTEXT_MARK,
    COMPACTION_CONTINUATION,
    _short,
    _tool_names,
    _tool_refs,
    estimate_prompt_tokens,
    is_turn_context,
    normalize_tool_protocol,
)


class Compactor(Protocol):
    async def compact(self, messages: List[Message], *, turn: int, context_limit: Optional[int],
                      tokens_used: int, context_left: Optional[int]) -> List[Message]:
        ...


@dataclass
class KeepDropPlan:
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


class KeepSystemRecentCompactor:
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


def compaction_header(dropped_messages: int, *, tokens: int) -> List[str]:
    return [COMPACTED_CONTEXT_MARK, f"Dropped {dropped_messages} earlier message(s) (~{tokens:,} tokens)."]


def dropped_turn_facts(turns: Sequence[Sequence[Message]]) -> List[str]:
    flat = [message for turn in turns for message in turn]
    names, refs = _tool_names(flat), _tool_refs(flat)
    asks = [_short(text_from_content(m.content), 120, 117) for m in flat if m.role == "user" and not is_turn_context(m)]
    asks = [ask for ask in asks if ask and not ask.startswith(COMPACTED_CONTEXT_MARK)]
    results = [str(m.tool_call_id or "") for m in flat if m.role == "tool"]
    tools = Counter(names.get(call_id, "tool") for call_id in results)
    observed = list(dict.fromkeys(refs[call_id] for call_id in results if refs.get(call_id)))
    lines = []
    if asks:
        lines.append("User asks: " + _format_listing(asks, 6, lambda ask: f'"{ask}"'))
    if tools:
        lines.append("Tools used: " + ", ".join(f"{name}×{n}" if n > 1 else name for name, n in tools.items()))
    if observed:
        lines.append("Already observed: " + _format_listing(observed, 10))
    return lines


def summarize_dropped_turns(turns: Sequence[Sequence[Message]], *, tokens: int) -> Message:
    lines = [*compaction_header(sum(map(len, turns)), tokens=tokens), *dropped_turn_facts(turns),
             COMPACTION_CONTINUATION]
    return Message(role="user", content="\n".join(lines))


def compaction_target(target_tokens: Optional[int], context_limit: Optional[int]) -> Optional[int]:
    if target_tokens is not None:
        return target_tokens
    return max(context_limit // 3, 1) if context_limit is not None else None


def plan_keep_drop(messages: List[Message], *, keep_recent_tools: int, target_tokens: Optional[int] = None,
                   context_limit: Optional[int] = None) -> KeepDropPlan:
    if keep_recent_tools < 1:
        raise ValueError("keep_recent_tools must be >= 1")
    valid = normalize_tool_protocol(messages)
    plan = KeepDropPlan(leading=valid[:1] if valid and valid[0].role == "system" else [])
    rest = valid[len(plan.leading):]
    if not rest:
        return plan
    first_user = next((m for m in rest if m.role == "user" and not is_turn_context(m)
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


def _format_listing(items: List[str], limit: int, fmt: Callable[[str], str] = str) -> str:
    more = f"; … ({len(items) - limit} more)" if len(items) > limit else ""
    return "; ".join(map(fmt, items[:limit])) + more


def _flatten(blocks: Sequence[Sequence[Message]]) -> List[Message]:
    return [message for block in blocks for message in block]


def _tool_count(blocks: Sequence[Sequence[Message]]) -> int:
    return sum(message.role == "tool" for message in _flatten(blocks))


def _blocks(messages: Sequence[Message]) -> List[List[Message]]:
    blocks: List[List[Message]] = []
    for message in messages:
        if message.role == "tool" and blocks and blocks[-1][0].role == "assistant" and blocks[-1][0].tool_calls:
            blocks[-1].append(message)
        else:
            blocks.append([message])
    return blocks


def _split_recent(blocks: List[List[Message]], keep_recent_tools: int) -> tuple[list, list]:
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
