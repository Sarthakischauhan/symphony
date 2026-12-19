from __future__ import annotations

import json
import time
from dataclasses import replace
from typing import Any, Dict, List, Optional

from core_ai.models.registry import get_model
from core_ai.types import Content, Message

from core_harness.budget import ContextBudget, ContextGrowth
from core_harness.compaction import Compactor
from core_harness.context import (
    COMPACTED_CONTEXT_MARK,
    DEFAULT_CONTEXT_LIMITS,
    EmitEvent,
    estimate_prompt_tokens,
)
from core_harness.events import with_ended
from core_harness.heap import ContextHeap, HeapEntry, heap_notice
from core_harness.offload import OffloadPolicy, OffloadResult, offload_tool_results
from core_harness.types import ToolCall


class HarnessState:
    def __init__(self, *, context_limits: Optional[Dict[str, int]] = None, context_warn_threshold: Optional[int] = None,
                 context_compact_ratio: Optional[float] = None, compactor: Optional[Compactor] = None,
                 context_target_tokens: Optional[int] = None, context_budget: Optional[ContextBudget] = None,
                 heap: Optional[ContextHeap] = None, heap_scope: str = "",
                 offload_policy: Optional[OffloadPolicy] = None) -> None:
        if context_target_tokens is not None and context_target_tokens < 1:
            raise ValueError("context_target_tokens must be positive or None")
        self.context_limits = {**DEFAULT_CONTEXT_LIMITS, **(context_limits or {})}
        self.context_warn_threshold = context_warn_threshold
        self.context_budget = context_budget or ContextBudget(ratio=context_compact_ratio)
        self.context_growth = ContextGrowth(self.context_budget.growth_turns)
        self.settled_tokens = 0
        self.compactor = compactor
        self.context_target_tokens = context_target_tokens
        self.heap = heap
        self.heap_scope = heap_scope
        self.offload_policy = offload_policy or OffloadPolicy(ratio=None)
        self.offload_exhausted = False

    @property
    def context_compact_ratio(self) -> Optional[float]:
        return self.context_budget.ratio

    def compact_threshold(self, context_limit: Optional[int]) -> Optional[int]:
        budget = self.context_budget
        if self.offload_exhausted and None not in (self.offload_policy.ratio, budget.ratio):
            budget = replace(budget, ratio=min(self.offload_policy.ratio, budget.ratio),
                             ceiling_tokens=self.offload_policy.ceiling_tokens or budget.ceiling_tokens)
        return budget.threshold(context_limit, growth=self.context_growth.peak, settled=self.settled_tokens)

    def add_user_message(self, messages: List[Message], content: Content) -> None:
        messages.append(Message(role="user", content=content))

    def add_assistant_message(self, messages: List[Message], content: str,
                              tool_calls: Optional[List[ToolCall]] = None, *,
                              provider_state: Optional[Dict[str, Any]] = None) -> None:
        calls = tool_calls or []
        message = Message(
            role="assistant", content=content,
            tool_calls=[{"id": call.id, "type": "function",
                         "function": {"name": call.name, "arguments": json.dumps(call.arguments)}}
                        for call in calls] or None,
            tool_call_metadata={call.id: dict(call.metadata) for call in calls if call.metadata} or None,
        )
        if provider_state is not None:
            message.provider_state = {**provider_state, "assistant_signature": message.assistant_signature()}
        messages.append(message)

    def add_tool_message(self, messages: List[Message], tool_call: ToolCall, content: Content) -> None:
        messages.append(Message(role="tool", content=content, tool_call_id=tool_call.id))

    def context_limit(self, model_id: str) -> Optional[int]:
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
        threshold = self.compact_threshold(context_limit)
        return (self.compactor is not None and None not in (threshold, estimated_tokens)
                and estimated_tokens >= threshold)

    async def maybe_offload(self, messages: List[Message], *, turn: int, context_limit: Optional[int],
                            tokens_used: int, emit: EmitEvent) -> Optional[OffloadResult]:
        if self.heap is None:
            return None
        started = time.monotonic()
        result = offload_tool_results(messages, self.heap, self.offload_policy, context_limit=context_limit,
                                      tokens_used=tokens_used, scope=self.heap_scope, turn=turn)
        trigger = self.offload_policy.trigger(context_limit)
        self.offload_exhausted = result is None and trigger is not None and tokens_used >= trigger
        if result is None:
            return None
        await emit("context_offloaded", with_ended({
            "turn": turn, "offloaded": len(result.entries), "heap_ids": [entry.id for entry in result.entries],
            "tokens_before": result.tokens_before, "tokens_after": result.tokens_after,
            "threshold": self.offload_policy.trigger(context_limit), "context_limit": context_limit,
        }, started))
        return result

    async def maybe_compact(self, messages: List[Message], *, turn: int, context_limit: Optional[int],
                            tokens_used: int, context_left: Optional[int], emit: EmitEvent) -> List[Message]:
        self.context_growth.observe(tokens_used)
        if not self.should_compact(tokens_used, context_limit):
            return messages
        return await self.compact(messages, turn=turn, context_limit=context_limit, tokens_used=tokens_used,
                                  context_left=context_left, emit=emit)

    async def compact(self, messages: List[Message], *, turn: int, context_limit: Optional[int], tokens_used: int,
                      context_left: Optional[int], emit: EmitEvent, manual: bool = False) -> List[Message]:
        if self.compactor is None:
            raise RuntimeError("no compactor is mounted on the harness state")
        flag = {"manual": True} if manual else {}
        before = {"message_count_before": len(messages), "estimated_tokens_before": estimate_prompt_tokens(messages)}
        started = time.monotonic()
        await emit("compaction_started", {"turn": turn, "message_count": len(messages), "tokens_used": tokens_used,
                                          "context_left": context_left, "ratio": self.context_compact_ratio,
                                          "threshold": self.compact_threshold(context_limit), **flag})
        compacted = await self.compactor.compact(messages, turn=turn, context_limit=context_limit,
                                                 tokens_used=tokens_used, context_left=context_left)
        archived = self.archive_dropped(messages, compacted, turn=turn)
        if archived:
            compacted = self.annotate_summary(messages, compacted, archived)
        after = estimate_prompt_tokens(compacted)
        self.settled_tokens = after
        self.context_growth.reset(after)
        await emit("compaction_completed", with_ended({
            "turn": turn, "message_count_before": before["message_count_before"],
            "message_count_after": len(compacted), "estimated_tokens_before": before["estimated_tokens_before"],
            "estimated_tokens_after": after, "context_limit": context_limit,
            **({"heap_entries": len(archived)} if self.heap is not None else {}), **flag,
        }, started))
        return compacted

    def archive_dropped(self, messages: List[Message], compacted: List[Message], *, turn: int) -> List[HeapEntry]:
        if self.heap is None:
            return []
        kept, original = {id(m) for m in compacted}, {id(m) for m in messages}
        dropped = [message for message in messages if id(message) not in kept]
        if not dropped:
            return []
        summaries = [message for message in compacted if id(message) not in original]
        return self.heap.archive(dropped, scope=self.heap_scope, turn=turn, summaries=summaries)

    def annotate_summary(self, messages: List[Message], compacted: List[Message],
                         archived: List[HeapEntry]) -> List[Message]:
        assert self.heap is not None
        notice = heap_notice(archived, self.heap.notes())
        original = {id(m) for m in messages}
        index = next((i for i, m in enumerate(compacted) if id(m) not in original and isinstance(m.content, str)
                      and m.content.startswith(COMPACTED_CONTEXT_MARK)), None)
        if notice is None or index is None:
            return compacted
        summary = compacted[index]
        annotated = summary.model_copy(update={"content": f"{summary.content}\n{notice}"})
        return [*compacted[:index], annotated, *compacted[index + 1:]]
