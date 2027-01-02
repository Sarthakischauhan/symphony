"""Lightweight TUI run state, Textual event message, and transcript view protocol."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Dict, Literal, Mapping, Optional, Protocol, Tuple

from textual.message import Message

from coding_agent.tui.tools import string_field

if TYPE_CHECKING:
    from coding_agent.tools.bash import Stream
    from coding_agent.tui.widgets.call import ToolOutcome

Phase = Literal["idle", "thinking", "streaming", "tool", "paused"]


@dataclass
class RunMetrics:
    prompt_tokens: int = 0
    completion_tokens: int = 0
    reasoning_tokens: int = 0
    total_tokens: int = 0
    cumulative_tokens: int = 0
    estimated: bool = False
    context_limit: Optional[int] = None
    context_left: Optional[int] = None
    tokens_used: int = 0
    utilization: Optional[float] = None
    session_cost: float = 0.0
    priced_model: str = ""
    model_costs: dict[str, float] = field(default_factory=dict)
    cache_read_tokens: int = 0
    cacheable_tokens: int = 0


@dataclass
class UiRunState:

    phase: Phase = "idle"
    model_id: str = ""
    turn: Optional[int] = None
    stream_text: str = ""
    reasoning_text: str = ""
    tool_args_preview: str = ""
    metrics: RunMetrics = field(default_factory=RunMetrics)
    detail: str = ""

    def set_model(self, model_id: str) -> None:
        if model_id != self.model_id:
            self.metrics.cache_read_tokens = 0
            self.metrics.cacheable_tokens = 0
            self.model_id = model_id

    def reset_for_run(self, *, model_id: str = "") -> None:
        self.set_model(model_id or self.model_id)
        context = self.metrics
        self.phase = "thinking"
        self.turn = None
        self.stream_text = ""
        self.reasoning_text = ""
        self.tool_args_preview = ""
        self.metrics = RunMetrics(
            context_limit=context.context_limit,
            context_left=context.context_left,
            tokens_used=context.tokens_used,
            utilization=context.utilization,
            session_cost=context.session_cost,
            priced_model=context.priced_model,
            model_costs=dict(context.model_costs),
            cache_read_tokens=context.cache_read_tokens,
            cacheable_tokens=context.cacheable_tokens,
        )
        self.detail = "starting"

    def restore_session(self, *, tokens_used: int, context_limit: Optional[int], costs: Mapping[str, float]) -> None:
        self.phase = "idle"
        self.detail = "ready"
        self.turn = None
        self.stream_text = ""
        self.reasoning_text = ""
        self.tool_args_preview = ""
        self.metrics = RunMetrics(
            tokens_used=tokens_used,
            session_cost=sum(costs.values()),
            priced_model=next(reversed(costs), ""),
            model_costs=dict(costs),
        )
        self.set_context_limit(context_limit)

    def begin_turn(self, turn: int) -> None:
        self.turn = turn
        self.phase = "thinking"
        self.stream_text = ""
        self.reasoning_text = ""
        self.tool_args_preview = ""
        self.detail = f"turn {turn}"

    def append_text(self, delta: str) -> None:
        self.phase = "streaming"
        self.stream_text += delta
        self.detail = "streaming"

    def update_usage(self, payload: Mapping[str, object]) -> None:
        m = self.metrics
        m.prompt_tokens = int(payload.get("prompt_tokens") or 0)
        m.completion_tokens = int(payload.get("completion_tokens") or 0)
        m.reasoning_tokens = int(payload.get("reasoning_tokens") or 0)
        m.total_tokens = int(payload.get("total_tokens") or 0)
        m.cumulative_tokens = int(payload.get("cumulative_tokens") or m.total_tokens)
        m.estimated = bool(payload.get("estimated", False))
        model = payload.get("model_id")
        if isinstance(model, str) and model:
            m.priced_model = model
        stored = payload.get("model_costs")
        if isinstance(stored, Mapping):
            costs = {
                str(name): float(amount)
                for name, amount in stored.items()
                if isinstance(name, str) and isinstance(amount, (int, float))
            }
            if costs:
                m.model_costs = costs
                m.session_cost = sum(costs.values())

    def record_cache(self, payload: Mapping[str, object]) -> None:
        if payload.get("purpose") == "summary":
            return
        model = payload.get("model_id")
        if isinstance(model, str) and model:
            if self.model_id and model != self.model_id:
                return
            if not self.model_id:
                self.set_model(model)
        read = payload.get("cache_read_tokens")
        if not isinstance(read, int):
            return
        m = self.metrics
        m.cache_read_tokens += read
        m.cacheable_tokens += int(payload.get("prompt_tokens") or 0) - int(payload.get("cache_write_tokens") or 0)

    def set_context_limit(self, limit: Optional[int]) -> None:
        m = self.metrics
        m.context_limit = limit
        if limit is None or limit <= 0:
            m.context_left = None
            m.utilization = None
            return
        m.context_left = max(limit - m.tokens_used, 0)
        m.utilization = min(m.tokens_used / limit, 1.0)

    def update_context(self, payload: Mapping[str, object]) -> None:
        m = self.metrics
        limit = payload.get("context_limit")
        left = payload.get("context_left")
        used = payload.get("tokens_used")
        m.context_limit = int(limit) if limit is not None else None
        m.context_left = int(left) if left is not None else None
        m.tokens_used = int(used) if used is not None else m.tokens_used
        util = payload.get("utilization")
        m.utilization = float(util) if util is not None else None

    def update_after_compaction(self, payload: Mapping[str, object]) -> bool:
        after = payload.get("estimated_tokens_after")
        if after is None:
            return False
        m = self.metrics
        limit = payload.get("context_limit")
        if limit is not None:
            m.context_limit = int(limit)
        m.tokens_used = int(after)
        if m.context_limit:
            m.context_left = max(m.context_limit - m.tokens_used, 0)
            m.utilization = min(m.tokens_used / m.context_limit, 1.0)
        else:
            m.context_left = None
            m.utilization = None
        return True

    def status_line(self, *, workspace: str = "") -> str:
        m = self.metrics
        parts: list[str] = []
        if self.model_id:
            parts.append(f"model={self.model_id}")
        if workspace:
            parts.append(f"ws={workspace}")
        parts.append(f"phase={self.phase}")
        if self.detail:
            parts.append(self.detail)

        tokens = m.tokens_used or m.total_tokens
        est = "~" if m.estimated and tokens else ""
        parts.append(f"tokens={est}{tokens}")

        if m.context_limit is not None:
            left = m.context_left if m.context_left is not None else "?"
            parts.append(f"context_left={left}/{m.context_limit}")
        elif m.context_left is not None:
            parts.append(f"context_left={m.context_left}")

        return "  ·  ".join(parts)


class HarnessEvent(Message):

    def __init__(self, event_type: Any, payload: Dict[str, Any]) -> None:
        super().__init__()
        self.event_type = event_type.value if isinstance(event_type, Enum) else str(event_type)
        self.payload = payload


ControlPlaneEvent = HarnessEvent

StatusFn = Callable[[str], None]
ScheduleFlush = Callable[[Callable[[], None]], None]
SavedCosts = Callable[[str], dict[str, float]]
ChromeSnapshot = Tuple[Any, ...]


class CompactionUpdate(Protocol):

    def __call__(self, text: str, hint: str = "", *, sticky: bool = False) -> None: ...


class TranscriptView(Protocol):

    def set_assistant(self, text: str, *, new: bool = False) -> None: ...

    def finish_assistant(self) -> None: ...

    def set_thinking(self, text: str) -> None: ...

    def set_working(self, detail: str = "") -> None: ...

    def set_churning(self, turn: int = 0) -> None: ...

    def set_reasoning(self, text: str, *, new: bool = False) -> None: ...

    def finish_reasoning(self) -> None: ...

    def finish_process(
        self, title: str, *, collapse: bool = True, verb: str = "", duration: str = ""
    ) -> None: ...

    def add_tool(self, call_id: str, name: str) -> None: ...

    def update_tool(
        self,
        call_id: str,
        *,
        tool_name: str = "tool",
        arguments: Optional[Mapping[str, Any]] = None,
        raw_arguments: str = "",
        status: str = "preparing",
        result: Any = None,
        outcome: ToolOutcome | None = None,
    ) -> None: ...

    def append_tool_output(self, call_id: str, chunk: str, stream: Stream = "stdout") -> None: ...

    def add_notice(self, text: str, tone: str = "info") -> None: ...

    def add_artifact(self, title: str, detail: str, path: Path) -> None: ...

    def remove_artifact(self, identifier: str) -> None: ...

    def mcp_status_changed(self, servers: list[dict[str, Any]]) -> None: ...

    def add_update(self, text: str, hint: str = "", *, sticky: bool = False) -> None: ...

    def add_run_summary(
        self,
        summary: str,
        *,
        label: str = "summary so far",
        event_type: str = "run_summary",
    ) -> None: ...


def _clean_reasoning(text: str) -> str:
    return re.sub(
        r"^\s*(?:#{1,6}\s*)?(?:\*{1,2}|_{1,2})?\s*"
        r"reasoning summary\s*(?:\*{1,2}|_{1,2})?\s*\n+",
        "",
        text,
        count=1,
        flags=re.IGNORECASE,
    )


def _compact_tokens(value: int) -> str:
    for divisor, suffix in ((1_000_000, "M"), (1_000, "k")):
        if value >= divisor:
            return f"{value / divisor:.2f}".rstrip("0").rstrip(".") + suffix
    return str(value)


def _tool_arguments_from_protocol(raw: str) -> Optional[dict[str, Any]]:
    if not raw:
        return None
    try:
        decoded = json.loads(raw)
    except json.JSONDecodeError:
        decoded = None
    if isinstance(decoded, dict):
        return decoded
    arguments: dict[str, Any] = {}
    for key in ("path", "command", "query", "pattern"):
        value = string_field(raw, key)
        if value is not None:
            arguments[key] = value
    return arguments or None


def _duration(seconds: float) -> str:
    minutes, seconds = divmod(max(0, int(seconds)), 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours}h {minutes}m {seconds}s"
    if minutes:
        return f"{minutes}m {seconds}s"
    return f"{seconds}s"


def _compaction_notice(payload: Mapping[str, Any]) -> str:
    before = payload.get("message_count_before", "?")
    after = payload.get("message_count_after", "?")
    text = f"Compacted · {before} → {after} messages"
    tokens_before = payload.get("estimated_tokens_before")
    tokens_after = payload.get("estimated_tokens_after")
    if isinstance(tokens_before, int) and isinstance(tokens_after, int):
        text += f" · ~{tokens_before:,} → ~{tokens_after:,} tokens"
    return text


def _no_saved_costs(session_id: str) -> dict[str, float]:
    del session_id
    return {}


__all__ = [
    "ChromeSnapshot",
    "CompactionUpdate",
    "ControlPlaneEvent",
    "HarnessEvent",
    "Phase",
    "RunMetrics",
    "SavedCosts",
    "ScheduleFlush",
    "StatusFn",
    "TranscriptView",
    "UiRunState",
    "_clean_reasoning",
    "_compact_tokens",
    "_compaction_notice",
    "_duration",
    "_no_saved_costs",
    "_tool_arguments_from_protocol",
]
