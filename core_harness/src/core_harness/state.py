from __future__ import annotations

import json
import time
from typing import Any, Dict, List, Optional

from core_ai.models.registry import get_model
from core_ai.types import Content, Message

from core_harness.compaction import Compactor
from core_harness.context import DEFAULT_CONTEXT_LIMITS, EmitEvent, estimate_prompt_tokens
from core_harness.events import with_ended
from core_harness.types import ToolCall

REGROWTH_CEILING = 0.9


class HarnessState:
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
        self.settled_tokens = 0

    def add_user_message(self, messages: List[Message], content: Content, *, message_id: Optional[str] = None) -> None:
        messages.append(Message(role="user", content=content, id=message_id))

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

    def lower_context_limit(self, model_id: str, rejected_tokens: int) -> int:
        """Remember that ``model_id`` refused a request of this size, and return the limit to use from now on."""
        known = self.context_limit(model_id)
        learned = max(rejected_tokens * 95 // 100, 1)
        self.context_limits[model_id] = learned if known is None else min(known, learned)
        return self.context_limits[model_id]

    def should_warn(self, context_left: Optional[int]) -> bool:
        return None not in (self.context_warn_threshold, context_left) and context_left <= self.context_warn_threshold

    def should_compact(self, estimated_tokens: Optional[int] = None, context_limit: Optional[int] = None) -> bool:
        """Past the threshold, and grown enough since the last compaction for another to be worth it."""
        threshold = self.compact_threshold(context_limit)
        if self.compactor is None or threshold is None or estimated_tokens is None:
            return False
        regrown = min(self.settled_tokens + threshold / 4, context_limit * REGROWTH_CEILING)
        return estimated_tokens >= max(threshold, regrown if self.settled_tokens else 0)

    def compact_threshold(self, context_limit: Optional[int]) -> Optional[float]:
        if self.context_compact_ratio is None or context_limit is None:
            return None
        return context_limit * self.context_compact_ratio

    async def maybe_compact(self, messages: List[Message], *, turn: int, context_limit: Optional[int],
                            tokens_used: int, context_left: Optional[int], emit: EmitEvent) -> List[Message]:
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
                                          "context_left": context_left, "ratio": self.context_compact_ratio, **flag})
        compacted = await self.compactor.compact(messages, turn=turn, context_limit=context_limit,
                                                 tokens_used=tokens_used, context_left=context_left)
        after = estimate_prompt_tokens(compacted)
        self.settled_tokens = max(tokens_used - before["estimated_tokens_before"] + after, 1)
        await emit("compaction_completed", with_ended({
            "turn": turn, "message_count_before": before["message_count_before"],
            "message_count_after": len(compacted), "estimated_tokens_before": before["estimated_tokens_before"],
            "estimated_tokens_after": after, "context_limit": context_limit, **flag,
        }, started))
        return compacted
