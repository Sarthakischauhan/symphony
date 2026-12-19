from __future__ import annotations

import math
from dataclasses import dataclass
from typing import List, Optional, Sequence

from core_ai.types import Message

from core_harness.context import (
    CLEARED_TOOL_RESULT_MARK,
    _tool_names,
    _tool_refs,
    estimate_message_tokens,
)
from core_harness.heap import ContextHeap, HeapEntry

DEFAULT_OFFLOAD_RATIO = 0.4
DEFAULT_OFFLOAD_TARGET_RATIO = 0.15


@dataclass(frozen=True)
class OffloadPolicy:
    ratio: Optional[float] = DEFAULT_OFFLOAD_RATIO
    target_ratio: float = DEFAULT_OFFLOAD_TARGET_RATIO
    keep_recent: int = 8
    min_chars: int = 2_000
    ceiling_tokens: Optional[int] = None

    def __post_init__(self) -> None:
        if self.ratio is not None and not 0 < self.ratio <= 1:
            raise ValueError("offload ratio must be in (0, 1] or None")
        if not 0 < self.target_ratio <= (self.ratio or 1):
            raise ValueError("offload target_ratio must be in (0, ratio]")
        if self.keep_recent < 0 or self.min_chars < 1:
            raise ValueError("keep_recent must be >= 0 and min_chars >= 1")
        if self.ceiling_tokens is not None and self.ceiling_tokens < 1:
            raise ValueError("ceiling_tokens must be positive or None")

    def scale(self, context_limit: int) -> float:
        assert self.ratio is not None
        if self.ceiling_tokens is None:
            return 1.0
        return min(1.0, self.ceiling_tokens / (context_limit * self.ratio))

    def trigger(self, context_limit: Optional[int]) -> Optional[int]:
        if self.ratio is None or context_limit is None:
            return None
        return max(math.ceil(context_limit * self.ratio * self.scale(context_limit)), 1)

    def target(self, context_limit: int) -> int:
        return max(math.ceil(context_limit * self.target_ratio * self.scale(context_limit)), 1)

    def min_batch(self, context_limit: int) -> int:
        assert self.ratio is not None
        gap = context_limit * (self.ratio - self.target_ratio) * self.scale(context_limit)
        return max(math.ceil(gap / 2), 1)


@dataclass(frozen=True)
class OffloadResult:
    messages: List[Message]
    entries: List[HeapEntry]
    tokens_before: int
    tokens_after: int

    @property
    def freed_tokens(self) -> int:
        return self.tokens_before - self.tokens_after


def offload_tool_results(messages: Sequence[Message], heap: ContextHeap, policy: OffloadPolicy, *,
                         context_limit: Optional[int], tokens_used: int, scope: str,
                         turn: int) -> Optional[OffloadResult]:
    trigger = policy.trigger(context_limit)
    if trigger is None or context_limit is None or tokens_used < trigger:
        return None
    target = policy.target(context_limit)
    tools = [index for index, message in enumerate(messages) if message.role == "tool"]
    protected = set(tools[len(tools) - policy.keep_recent:]) if policy.keep_recent else set()
    names, refs = _tool_names(messages), _tool_refs(messages)
    planned, tokens = [], tokens_used
    for index in tools:
        if tokens <= target:
            break
        message = messages[index]
        text = message.content if isinstance(message.content, str) else None
        if (index in protected or text is None or len(text) < policy.min_chars
                or text.startswith(CLEARED_TOOL_RESULT_MARK)):
            continue
        call_id = str(message.tool_call_id or "")
        name, ref = names.get(call_id), refs.get(call_id)
        draft = message.model_copy(update={"content": _stub_text("h000000", ref or name, len(text))})
        tokens -= estimate_message_tokens(message) - estimate_message_tokens(draft)
        planned.append((index, text, name, ref))
    if not planned or tokens_used - tokens < policy.min_batch(context_limit):
        return None
    result, entries, tokens = list(messages), [], tokens_used
    for index, text, name, ref in planned:
        entry = heap.offload(text, scope=scope, turn=turn, tool_name=name, ref=ref)
        result[index] = messages[index].model_copy(update={"content": offload_stub(entry, len(text))})
        tokens -= estimate_message_tokens(messages[index]) - estimate_message_tokens(result[index])
        entries.append(entry)
    return OffloadResult(messages=result, entries=entries, tokens_before=tokens_used, tokens_after=tokens)


def offload_stub(entry: HeapEntry, chars: int) -> str:
    return _stub_text(entry.id, entry.ref or entry.tool_name, chars)


def _stub_text(entry_id: str, source: Optional[str], chars: int) -> str:
    return (f"{CLEARED_TOOL_RESULT_MARK} {entry_id} · {source or 'tool'} · {chars:,} chars archived in the context "
            f"heap. Read it in full by id {entry_id} instead of re-running the call.]")
