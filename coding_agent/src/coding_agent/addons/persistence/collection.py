"""Which journal events fold away once a run ends. Light enough for the TUI's first paint."""

from __future__ import annotations

from typing import Any, Mapping

TERMINAL_EVENT_TYPES = frozenset({"run_completed", "run_failed", "run_cancelled", "run_limit_exceeded"})
# Mid-run events marked ``collected`` after the run; the prompt and final answer stay visible.
COLLECTABLE_EVENT_TYPES = frozenset({
    "turn_started", "turn_completed", "model_retry_scheduled", "tool_call_started", "tool_execution_started",
    "tool_execution_completed", "usage", "context", "context_warning", "compaction_started",
    "compaction_completed", "context_offloaded", "message_injected", "waiting_for_children", "agent_spawned",
    "agent_completed", "agent_failed",
})
EventKey = tuple[str, int]


def is_collected(payload: Mapping[str, Any] | None) -> bool:
    return bool(payload and payload.get("collected") is True)


def event_key(payload: Mapping[str, Any] | None) -> EventKey | None:
    """``(run_id, seq)``: a stamped harness event's identity."""
    run_id, seq = (payload or {}).get("run_id"), (payload or {}).get("seq")
    return (str(run_id), seq) if run_id and isinstance(seq, int) else None
