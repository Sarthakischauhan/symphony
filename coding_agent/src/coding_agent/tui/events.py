"""Harness events to TUI: the Textual event sink, per-run UI state, and the presenter that turns events into transcript updates."""
from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Dict, Literal, Mapping, Optional, Protocol, Tuple

from textual.message import Message

from coding_agent.addons.persistence.collection import is_collected
from coding_agent.commands.performance import RunPerformance
from coding_agent.tui.tools import choose_completion_verb, string_field
from coding_agent.tui.transcript import decision_text, preview_text
from coding_agent.tui.widgets.call import ToolOutcome

if TYPE_CHECKING:
    from coding_agent.tools.bash import Stream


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
    # Running USD total for this session, summed the way OpenCode sums message cost.
    session_cost: float = 0.0
    priced_model: str = ""
    # Per-model spend, so a click on the total can show where it went.
    model_costs: dict[str, float] = field(default_factory=dict)
    cache_read_tokens: int = 0
    cacheable_tokens: int = 0


@dataclass
class UiRunState:
    """Tracks live streaming + metrics for the status/live panes."""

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
        # Context usage describes the active session, not just the next turn.
        # Preserve it while clearing per-run token accounting so the footer
        # does not briefly fall back to an empty/unknown state.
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
        """Replace every session-scoped figure with the one session's.

        ``reset_for_run`` keeps context usage and spend across turns on purpose.
        A different session (``/new``, resume) must not inherit them.
        """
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
        model = payload.get("model_id")
        if isinstance(model, str) and model and model != self.model_id:
            return
        read = payload.get("cache_read_tokens")
        if not isinstance(read, int):
            return
        m = self.metrics
        m.cache_read_tokens += read
        m.cacheable_tokens += int(payload.get("prompt_tokens") or 0) - int(payload.get("cache_write_tokens") or 0)

    def set_context_limit(self, limit: Optional[int]) -> None:
        """Apply a model context limit and recalculate all derived metrics."""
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
        """Re-derive context metrics from a ``compaction_completed`` payload.

        The harness reports the post-compact prompt size as an estimate; the
        footer should reflect it immediately instead of waiting for the next
        ``context`` event. Returns False when the payload carries no estimate.
        """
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
    """Posted onto the Textual app when the harness emits an event."""

    def __init__(self, event_type: Any, payload: Dict[str, Any]) -> None:
        super().__init__()
        self.event_type = event_type.value if isinstance(event_type, Enum) else str(event_type)
        self.payload = payload


ControlPlaneEvent = HarnessEvent






StatusFn = Callable[[str], None]


ScheduleFlush = Callable[[Callable[[], None]], None]


SavedCosts = Callable[[str], dict[str, float]]


class CompactionUpdate(Protocol):
    """Banner callback. ``sticky`` keeps the starting banner up until it is replaced."""

    def __call__(self, text: str, hint: str = "", *, sticky: bool = False) -> None: ...


ChromeSnapshot = Tuple[Any, ...]


_BUFFERED_PAINT_EVENT_TYPES = frozenset(
    {"text_delta", "reasoning_delta", "tool_call_delta", "tool_call_arguments"}
)


def _clean_reasoning(text: str) -> str:
    """Remove provider labels that duplicate the UI's Thought disclosure."""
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
    """Read plain tool values from streamed protocol JSON, including partial blobs."""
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
    """Finished-compaction banner: message counts and, when known, token estimates."""
    before = payload.get("message_count_before", "?")
    after = payload.get("message_count_after", "?")
    text = f"Compacted · {before} → {after} messages"
    tokens_before = payload.get("estimated_tokens_before")
    tokens_after = payload.get("estimated_tokens_after")
    if isinstance(tokens_before, int) and isinstance(tokens_after, int):
        text += f" · ~{tokens_before:,} → ~{tokens_after:,} tokens"
    return text


def _no_saved_costs(session_id: str) -> dict[str, float]:
    return {}


class TranscriptView(Protocol):
    """Small rendering boundary, deliberately free of Textual types."""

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


class EventPresenter:
    """Stateful event reducer that updates a transcript view."""

    def __init__(
        self,
        *,
        state: UiRunState,
        view: TranscriptView,
        set_status: StatusFn,
        workspace: str = "",
        schedule_flush: Optional[ScheduleFlush] = None,
        saved_costs: SavedCosts = _no_saved_costs,
        compaction_update: Optional[CompactionUpdate] = None,
    ) -> None:
        self.state = state
        self.view = view
        self._saved_costs = saved_costs
        # Where compaction progress shows. The app uses its composer banner; a
        # composer-less view passes a transcript notice instead.
        self._compaction_update = compaction_update or view.add_update
        self._set_status = set_status
        self.workspace = workspace
        self._schedule_flush = schedule_flush
        self._assistant_open = False
        self._tool_names: dict[str, str] = {}
        self._tool_argument_chunks: dict[str, list[str]] = {}
        self._tool_argument_tails: dict[str, str] = {}
        self._reasoning_parts: dict[int, str] = {}
        self._reasoning_active = False
        self._pending_assistant: Optional[tuple[str, bool]] = None
        self._pending_reasoning: Optional[tuple[str, bool]] = None
        self._pending_tool_paints: dict[str, None] = {}
        self._pending_tool_output: dict[str, list[tuple[Stream, list[str]]]] = {}
        self._pending_thinking: Optional[str] = None
        self._pending_chrome = False
        self._flush_scheduled = False
        self._stream_generation = 0
        self._last_chrome: Optional[ChromeSnapshot] = None
        self._started_at: Optional[float] = None
        self._completed_run_ids: set[str] = set()
        self._recapped_run_id = ""
        self._started_ts: Optional[float] = None
        self._elapsed_seconds: Optional[float] = None
        self._model_turns: set[int] = set()
        self._tool_executions: set[str] = set()
        self._usage_estimated = False
        self.performance = RunPerformance()
        self._handlers: dict[str, Callable[[Mapping[str, Any]], None]] = {
            "artifact_created": self._on_artifact_created,
            "artifact_updated": self._on_artifact_updated,
            "artifact_deleted": self._on_artifact_deleted,
            "auto_decision": self._on_auto_decision,
            "run_started": self._on_run_started,
            "run_completed": self._on_run_completed,
            "run_summary": self._on_run_summary,
            "run_failed": self._on_run_failed,
            "run_cancelled": self._on_run_cancelled,
            "run_limit_exceeded": self._on_run_limit_exceeded,
            "turn_started": self._on_turn_started,
            "turn_completed": self._on_turn_completed,
            "response_interrupted": self._on_response_interrupted,
            "model_retry_scheduled": self._on_model_retry_scheduled,
            "text_delta": self._on_text_delta,
            "reasoning_delta": self._on_reasoning_delta,
            "tool_call_started": self._on_tool_call_started,
            "tool_call_delta": self._on_tool_call_delta,
            "tool_call_arguments": self._on_tool_call_arguments,
            "tool_execution_started": self._on_tool_execution_started,
            "tool_execution_output": self._on_tool_execution_output,
            "tool_execution_completed": self._on_tool_execution_completed,
            "usage": self._on_usage,
            "context": self._on_context,
            "context_warning": self._on_context_warning,
            "context_image_projection": lambda payload: self.view.add_notice(
                str(payload.get("message") or "Older images omitted; originals retained."), "warning"
            ),
            "compaction_started": self._on_compaction_started,
            "compaction_completed": self._on_compaction_completed,
            "paused": self._on_paused,
            "resumed": self._on_resumed,
            "message_injected": self._on_message_injected,
            "inbox_item_received": self._on_inbox_item_received,
            "inbox_wake_suppressed": self._on_inbox_wake_suppressed,
            "inbox_failed": self._on_inbox_failed,
            "waiting_for_children": self._on_waiting_for_children,
            "child_progress": lambda payload: self.view.add_notice(str(payload.get("message") or "Child progress"), "warning"),
            "subagent_step": self._on_subagent_step,
            "question_asked": self._on_question_asked,
            "config_changed": self._on_config_changed,
            "plugin_event": self._on_plugin_event,
            "mcp_status": self._on_mcp_status,
        }

    def _chrome_snapshot(self) -> ChromeSnapshot:
        m = self.state.metrics
        return (
            self.state.phase,
            self.state.detail,
            self.state.status_line(workspace=self.workspace),
            m.prompt_tokens,
            m.completion_tokens,
            m.reasoning_tokens,
            m.total_tokens,
            m.cumulative_tokens,
            m.tokens_used,
            m.context_limit,
            m.context_left,
            m.utilization,
            m.estimated,
            m.session_cost,
            m.cache_read_tokens,
            m.cacheable_tokens,
        )

    def _show_banner(self, event_type: str, payload: Optional[Mapping[str, Any]] = None) -> None:
        """Show a composer banner when this event has one. Otherwise stay quiet."""
        from coding_agent.tui.chrome import update_banner

        built = update_banner(event_type, dict(payload or {}))
        if built is None:
            return
        title, hint = built
        self.view.add_update(title, hint)

    def refresh_chrome(self) -> None:
        snapshot = self._chrome_snapshot()
        if snapshot == self._last_chrome:
            return
        self._last_chrome = snapshot
        self._set_status(self.state.status_line(workspace=self.workspace))

    def handle(self, event_type: str, payload: Optional[Mapping[str, Any]] = None) -> None:
        payload = payload or {}
        if event_type in {"collected", "run_completed_meta"} or is_collected(payload):
            # Mid-run work already folded into the completed-run collection.
            # Honour the sticky tag so resume cannot resurrect live cards.
            return
        self.performance.observe(event_type, payload)
        before = self._chrome_snapshot()
        # Observations must not turn an interleaved stream into per-event paints.
        observational = event_type in {"usage", "context", "tool_execution_output"}
        if event_type not in _BUFFERED_PAINT_EVENT_TYPES and not observational:
            if event_type != "run_started":
                self.flush_stream_paints()
        handler = self._handlers.get(event_type)
        if handler is None:
            self.view.add_notice(f"{event_type} · {preview_text(payload)}")
        else:
            handler(payload)
        after = self._chrome_snapshot()
        if after != before:
            if observational:
                self._pending_chrome = True
            else:
                self.refresh_chrome()
        if event_type in _BUFFERED_PAINT_EVENT_TYPES or observational:
            self._request_stream_flush()

    def _on_artifact_created(self, payload: Mapping[str, Any]) -> None:
        self.show_artifact(payload, updated=False)

    def _on_artifact_updated(self, payload: Mapping[str, Any]) -> None:
        self.show_artifact(payload, updated=True)

    def _on_artifact_deleted(self, payload: Mapping[str, Any]) -> None:
        identifier = payload.get("id")
        if isinstance(identifier, str):
            self.view.remove_artifact(identifier)
            self.view.add_notice(f"Artifact deleted · {identifier}")

    def show_artifact(self, payload: Mapping[str, Any], *, updated: bool) -> None:
        """``Artifact: <title>`` with its kind, version and entry path."""
        path, title = payload.get("path"), payload.get("title")
        if not isinstance(path, str) or not isinstance(title, str):
            return
        detail = f"{payload.get('kind')} · v{payload.get('version')}"
        if updated:
            detail += " · updated"
        self.view.add_artifact(title, detail, Path(path))

    def _on_auto_decision(self, payload: Mapping[str, Any]) -> None:
        self.view.add_notice(decision_text(payload))

    def flush_stream_to_log(self) -> None:
        """Paint any buffered stream text, then close the live assistant widget."""
        self.flush_stream_paints()
        self.view.finish_assistant()
        self._assistant_open = False

    def flush_stream_paints(self) -> None:
        """Apply buffered stream, tool output, and usage widget updates."""
        self._flush_scheduled = False
        # Invalidate callbacks left queued after a structural event drains us.
        self._stream_generation += 1
        if self._pending_chrome:
            self._pending_chrome = False
            self.refresh_chrome()
        pending_thinking = self._pending_thinking
        self._pending_thinking = None
        pending_output = self._pending_tool_output
        self._pending_tool_output = {}
        pending_reasoning = self._pending_reasoning
        pending_assistant = self._pending_assistant
        self._pending_reasoning = None
        self._pending_assistant = None
        pending_tools = tuple(self._pending_tool_paints)
        self._pending_tool_paints.clear()
        if pending_thinking is not None:
            self.view.set_thinking(pending_thinking)
        if pending_reasoning is not None:
            text, new = pending_reasoning
            self.view.set_reasoning(text, new=new)
        if pending_assistant is not None:
            text, new = pending_assistant
            self.view.set_assistant(text, new=new)
        for call_id in pending_tools:
            self._paint_pending_tool(call_id)
        for call_id, chunks in pending_output.items():
            for stream, fragments in chunks:
                self.view.append_tool_output(call_id, "".join(fragments), stream)

    def _paint_pending_tool(self, call_id: str) -> None:
        """Mount/update a buffered tool paint only when the real name is known."""
        tool_name = self._tool_names.get(call_id)
        if tool_name is None:
            # Hold rather than flash a nameless "Tool" title.
            self._pending_tool_paints[call_id] = None
            return
        raw = "".join(self._tool_argument_chunks.get(call_id, ()))
        self.view.update_tool(
            call_id,
            tool_name=tool_name,
            arguments=_tool_arguments_from_protocol(raw),
            raw_arguments=raw,
        )

    def _request_stream_flush(self) -> None:
        """Schedule one paint for all deltas received during this interval."""
        if (
            self._pending_assistant is None
            and self._pending_reasoning is None
            and not self._pending_tool_paints
            and not self._pending_tool_output
            and self._pending_thinking is None
            and not self._pending_chrome
        ):
            return
        if self._schedule_flush is None:
            self.flush_stream_paints()
            return
        if self._flush_scheduled:
            return
        self._flush_scheduled = True
        generation = self._stream_generation

        def flush_if_current() -> None:
            if generation == self._stream_generation:
                self.flush_stream_paints()

        self._schedule_flush(flush_if_current)

    def _buffer_assistant(self, text: str, *, new: bool) -> None:
        if self._pending_assistant is None:
            self._pending_assistant = (text, new)
            return
        _, was_new = self._pending_assistant
        self._pending_assistant = (text, was_new or new)

    def _buffer_reasoning(self, text: str, *, new: bool) -> None:
        if self._pending_reasoning is None:
            self._pending_reasoning = (text, new)
            return
        _, was_new = self._pending_reasoning
        self._pending_reasoning = (text, was_new or new)

    def _usage_text(self, prefix: str = "Thinking") -> str:
        m = self.state.metrics
        if not (m.prompt_tokens or m.completion_tokens):
            turn = f" · turn {self.state.turn + 1}" if self.state.turn is not None else ""
            return f"{prefix}{turn}"
        estimate = "~" if m.estimated else ""
        text = (
            f"{prefix} · {estimate}{m.prompt_tokens:,} in / "
            f"{estimate}{m.completion_tokens:,} out"
        )
        if m.reasoning_tokens:
            text += f" · {m.reasoning_tokens:,} reasoning"
        return text

    # Run lifecycle
    def _on_run_started(self, payload: Mapping[str, Any]) -> None:
        self._completed_run_ids.clear()
        self.state.reset_for_run(model_id=str(payload.get("model_id") or self.state.model_id))
        self._started_at = time.monotonic()
        self._started_ts = payload.get("ts")
        self._elapsed_seconds = None
        self._model_turns.clear()
        self._tool_executions.clear()
        self._usage_estimated = False
        self._assistant_open = False
        self._tool_names.clear()
        self._tool_argument_chunks.clear()
        self._tool_argument_tails.clear()
        self._reasoning_parts.clear()
        self._reasoning_active = False
        self._pending_assistant = None
        self._pending_reasoning = None
        self._pending_tool_paints.clear()
        self._pending_tool_output.clear()
        self._pending_thinking = None
        self._pending_chrome = False
        self._flush_scheduled = False
        self._stream_generation += 1
        self.view.set_thinking("Thinking…")

    def _on_run_completed(self, payload: Mapping[str, Any]) -> None:
        self._completed_run_ids.add(str(payload.get("run_id") or ""))
        self._finish_reasoning()
        stored = payload.get("elapsed_seconds")
        if isinstance(stored, (int, float)):
            self._elapsed_seconds = max(0.0, float(stored))
        elif self._started_ts is not None and payload.get("ts") is not None:
            self._elapsed_seconds = max(0.0, payload["ts"] - self._started_ts)
        elif self._started_at is not None:
            self._elapsed_seconds = max(0.0, time.monotonic() - self._started_at)
        if self._elapsed_seconds is not None:
            payload.setdefault("elapsed_seconds", self._elapsed_seconds)
            payload.setdefault("duration", _duration(self._elapsed_seconds))
        payload.setdefault("completion_verb", choose_completion_verb())
        usage = payload.get("usage") or {}
        context = payload.get("context") or {}
        if usage:
            self.state.update_usage(
                {
                    **usage,
                    "cumulative_tokens": usage.get("total_tokens", 0),
                    "estimated": self._usage_estimated,
                }
            )
        if context:
            self.state.update_context(context)
        self.state.phase = "idle"
        self.state.detail = "ready"
        completed = self._completed_text()
        final_output = str(payload.get("output_text") or "")
        if final_output:
            # Install the authoritative final response while the process is
            # still open; finish_assistant() then freezes it as Markdown.
            self.view.set_assistant(final_output)
        self.view.finish_assistant()
        self.view.set_thinking(completed)
        self.view.finish_process(
            completed,
            verb=str(payload.get("completion_verb") or ""),
            duration=str(payload.get("duration") or ""),
        )
        self._assistant_open = False

    def _on_run_summary(self, payload: Mapping[str, Any]) -> None:
        summary = str(payload.get("summary") or "").strip()
        if not summary:
            return
        label = str(payload.get("label") or "summary so far").strip() or "summary so far"
        kind = "turn_recap" if payload.get("kind") == "turn_recap" else "run_summary"
        if kind == "turn_recap":
            run_id = str(payload.get("run_id") or "")
            if (not run_id or run_id not in self._completed_run_ids
                    or run_id == self._recapped_run_id or self.state.phase != "idle"):
                return
            self._recapped_run_id = run_id
        self.view.add_run_summary(summary, label=label, event_type=kind)

    def _completed_text(self) -> str:
        m = self.state.metrics
        elapsed = _duration(self._elapsed_seconds) if self._elapsed_seconds is not None else "—"
        estimate = "~" if m.estimated else ""
        models = len(self._model_turns)
        tools = len(self._tool_executions)
        return (
            f"{elapsed} (↑{estimate}{_compact_tokens(m.prompt_tokens)} "
            f"↓{estimate}{_compact_tokens(m.completion_tokens)})"
            f" · {models} model call{'s' if models != 1 else ''}"
            f" · {tools} tool call{'s' if tools != 1 else ''}"
        )

    def _on_run_failed(self, payload: Mapping[str, Any]) -> None:
        self._finish_reasoning()
        self.state.phase = "idle"
        self.state.detail = "failed"
        self.view.set_thinking("Stopped with an error")
        self._show_banner("run_failed", payload)
        message = " ".join(str(payload.get("message") or "").split())
        title = f"Stopped with an error: {message[:500]}" if message else "Stopped with an error"
        self.view.finish_process(title, collapse=False)

    def _on_run_cancelled(self, payload: Mapping[str, Any]) -> None:
        self._finish_reasoning()
        self.state.phase = "idle"
        self.state.detail = "cancelled"
        self.view.set_thinking("Cancelled")
        self._show_banner("run_cancelled", payload)
        self.view.finish_process("Cancelled", collapse=False)

    def _on_run_limit_exceeded(self, payload: Mapping[str, Any]) -> None:
        self._finish_reasoning()
        self.state.phase = "idle"
        self.state.detail = "limit exceeded"
        self.view.set_thinking("Stopped at a run limit")
        self._show_banner("run_limit_exceeded", payload)
        self.view.finish_process("Stopped at a run limit", collapse=False)

    # Turns and streaming
    def _on_turn_started(self, payload: Mapping[str, Any]) -> None:
        turn = int(payload.get("turn") or 0)
        self._model_turns.add(turn)
        self.state.begin_turn(turn)
        self._assistant_open = False
        self.view.set_churning(turn)

    def _on_response_interrupted(self, payload: Mapping[str, Any]) -> None:
        self.flush_stream_to_log()
        message = " ".join(str(payload.get("message") or "").split())
        if not message:
            message = "The response stream ended early. The response above may be incomplete."
        self.state.detail = "response interrupted"
        self.view.add_notice(f":: {message}", "error")
        self.view.add_update(message, "continue ?")

    def _on_turn_completed(self, payload: Mapping[str, Any]) -> None:
        self._finish_reasoning()
        self.state.detail = "running tools" if payload.get("had_tool_calls") else "finishing"
        if not payload.get("had_tool_calls"):
            self.view.finish_assistant()
            self._assistant_open = False

    def _on_model_retry_scheduled(self, payload: Mapping[str, Any]) -> None:
        retry_after = float(payload.get("retry_after") or 0.0)
        attempt = int(payload.get("attempt") or 1)
        reason = str(payload.get("reason") or "rate_limit")
        if payload.get("resets_stream"):
            self._pending_assistant = None
            self._pending_reasoning = None
            if self._reasoning_active:
                self.view.set_reasoning("")
            self._finish_reasoning()
            self._reasoning_parts.clear()
            self.state.stream_text = ""
            self.state.reasoning_text = ""
            if self._assistant_open:
                self.view.set_assistant("")
        delay = (
            f"{retry_after:.1f}s"
            if retry_after < 10 and not retry_after.is_integer()
            else f"{retry_after:.0f}s"
        )
        self.state.phase = "thinking"
        labels = {
            "rate_limit": "rate limited",
            "ssl_mac_error": "SSL MAC error",
            "ssl_error": "SSL error",
            "server_error": "server error",
            "stream_error": "stream error",
            "connection_error": "connection error",
            "timeout": "timed out",
        }
        label = labels.get(reason, reason.replace("_", " "))
        self.state.detail = f"{label}; retrying in {delay}"
        working = label[0].upper() + label[1:] if label else label
        self.view.set_working(
            f"{working} · retrying in {delay} · attempt {attempt}"
        )

    def _on_text_delta(self, payload: Mapping[str, Any]) -> None:
        delta = str(payload.get("delta") or "")
        if not delta:
            return
        self._finish_reasoning()
        is_new = not self._assistant_open
        if is_new:
            self.state.stream_text = ""
        self.state.append_text(delta)
        self._assistant_open = True
        self._buffer_assistant(self.state.stream_text, new=is_new)

    def _on_reasoning_delta(self, payload: Mapping[str, Any]) -> None:
        delta = str(payload.get("delta") or "")
        if not delta:
            return
        index = int(payload.get("summary_index") or 0)
        is_new = not self._reasoning_active
        self._reasoning_active = True
        cumulative_text = str(payload.get("text") or "")
        # Gemini emits one thought part per event and always reports summary
        # index 0. The next part would otherwise replace the previous one
        # before the scheduled paint, so the transcript only kept the last
        # fragment. A cumulative snapshot continues the same part; anything
        # else starts a new block.
        if cumulative_text and not cumulative_text.startswith(
            self._reasoning_parts.get(index, "")
        ):
            self._finish_reasoning()
            self._reasoning_active = True
            is_new = True
        if cumulative_text:
            # Some adapters include the complete content accumulated so far;
            # retain that form without appending it twice.
            self._reasoning_parts[index] = _clean_reasoning(cumulative_text)
        else:
            # Delta-only providers (for example Anthropic thinking streams)
            # require incremental accumulation rather than replacement.
            previous = self._reasoning_parts.get(index, "")
            self._reasoning_parts[index] = previous + delta
        text = "\n\n".join(
            self._reasoning_parts[key] for key in sorted(self._reasoning_parts)
        )
        self.state.reasoning_text = text
        self.state.phase = "thinking"
        self.state.detail = "reasoning"
        self._buffer_reasoning(text, new=is_new)

    def _finish_reasoning(self) -> None:
        pending = self._pending_reasoning
        if pending is not None:
            self._pending_reasoning = None
            text, new = pending
            self.view.set_reasoning(text, new=new)
        if not self._reasoning_active:
            return
        self.view.finish_reasoning()
        self._reasoning_active = False
        self._reasoning_parts.clear()

    # Tools
    def _on_tool_call_started(self, payload: Mapping[str, Any]) -> None:
        self._finish_reasoning()
        self.view.finish_assistant()
        self._assistant_open = False
        call_id = str(payload.get("tool_call_id") or "tool")
        name = str(payload.get("tool_name") or "tool")
        self._tool_names[call_id] = name
        self._tool_argument_chunks[call_id] = []
        self._tool_argument_tails[call_id] = ""
        self.state.phase = "tool"
        self.state.detail = f"preparing {name}"
        # Do not mount an empty widget yet. The authoritative tool name and
        # complete arguments arrive with tool_execution_started.

    def _on_tool_call_delta(self, payload: Mapping[str, Any]) -> None:
        call_id = str(payload.get("tool_call_id") or "tool")
        delta = str(payload.get("delta") or "")
        self._tool_argument_chunks.setdefault(call_id, []).append(delta)
        tail = (self._tool_argument_tails.get(call_id, "") + delta)[-80:]
        self._tool_argument_tails[call_id] = tail
        self.state.phase = "tool"
        self.state.tool_args_preview = tail
        self._pending_tool_paints[call_id] = None

    def _on_tool_call_arguments(self, payload: Mapping[str, Any]) -> None:
        # Responses API completion events carry a full snapshot, sometimes
        # twice. Replace the streamed fragments rather than appending it.
        call_id = str(payload.get("tool_call_id") or "tool")
        raw = payload.get("arguments")
        if not isinstance(raw, str):
            return
        self._tool_argument_chunks[call_id] = [raw]
        self._tool_argument_tails[call_id] = raw[-80:]
        self.state.phase = "tool"
        self.state.tool_args_preview = raw[-80:]
        self._pending_tool_paints[call_id] = None

    def _on_tool_execution_started(self, payload: Mapping[str, Any]) -> None:
        call_id = str(payload.get("tool_call_id") or "tool")
        self._tool_executions.add(call_id)
        name = str(payload.get("tool_name") or self._tool_names.get(call_id, "tool"))
        # Always stamp and mount with the real name. `_tool_names` means
        # "name known", not "widget already mounted".
        self._tool_names[call_id] = name
        self.state.phase = "tool"
        self.state.detail = f"running {name}"
        self.view.update_tool(
            call_id,
            tool_name=name,
            arguments=payload.get("arguments") or {},
            status="running",
        )

    def _on_tool_execution_output(self, payload: Mapping[str, Any]) -> None:
        """A streamed output chunk from a running tool (shown by Bash cards)."""
        chunk = str(payload.get("delta") or "")
        if chunk:
            call_id = str(payload.get("tool_call_id") or "tool")
            stream: Stream = "stderr" if payload.get("stream") == "stderr" else "stdout"
            pending = self._pending_tool_output.setdefault(call_id, [])
            if pending and pending[-1][0] == stream:
                pending[-1][1].append(chunk)
            else:
                pending.append((stream, [chunk]))

    def _on_tool_execution_completed(self, payload: Mapping[str, Any]) -> None:
        call_id = str(payload.get("tool_call_id") or "tool")
        self.state.phase = "thinking"
        self.state.detail = f"finished {payload.get('tool_name') or 'tool'}"
        status = "failed" if payload.get("status") in {"error", "cancelled", "timeout"} else "done"
        self.view.update_tool(
            call_id,
            tool_name=str(payload.get("tool_name") or self._tool_names.get(call_id, "tool")),
            status=status,
            result=payload.get("result", ""),
            outcome=ToolOutcome.from_payload(payload),
        )
        self._tool_argument_chunks.pop(call_id, None)
        self._tool_argument_tails.pop(call_id, None)

    # Metrics and context
    def _on_usage(self, payload: Mapping[str, Any]) -> None:
        self._usage_estimated |= bool(payload.get("estimated", False))
        stored = self._saved_costs(str(payload.get("session_id") or ""))
        self.state.update_usage({**payload, "model_costs": stored} if stored else payload)
        self.state.record_cache(payload)
        self._pending_thinking = self._usage_text()

    def _on_context(self, payload: Mapping[str, Any]) -> None:
        self.state.update_context(payload)

    def _on_context_warning(self, payload: Mapping[str, Any]) -> None:
        left = payload.get("context_left")
        message = (
            f"Context is running low · {left:,} tokens left"
            if isinstance(left, int)
            else "Context is running low"
        )
        self.view.add_notice(message, "warning")

    def _on_compaction_started(self, payload: Mapping[str, Any]) -> None:
        self.state.detail = "compacting context"
        # The model call can take a while. Keep this lower banner up until
        # compaction_completed replaces it; do not claim the work is done.
        before = payload.get("message_count", "?")
        self._compaction_update(
            f"Starting compaction · {before} messages",
            sticky=True,
        )

    def _on_compaction_completed(self, payload: Mapping[str, Any]) -> None:
        self.state.update_after_compaction(payload)
        if payload.get("manual"):
            self.state.detail = "ready"
        self._compaction_update(_compaction_notice(payload))

    def _on_paused(self, payload: Mapping[str, Any]) -> None:
        self.state.phase = "paused"
        self.state.detail = "paused"
        self.view.set_thinking("Paused")

    def _on_resumed(self, payload: Mapping[str, Any]) -> None:
        self.state.phase = "thinking"
        self.state.detail = "resumed"
        self.view.set_thinking("Resuming…")

    def _on_message_injected(self, payload: Mapping[str, Any]) -> None:
        if payload.get("source") == "subagent" or payload.get("origin") == "automated":
            return  # The child's lifecycle card already presents this result.
        role = payload.get("role", "user")
        content = preview_text(payload.get("content", ""))
        self.view.add_notice(f"Injected {role} message · {content}")

    def _on_inbox_item_received(self, payload: Mapping[str, Any]) -> None:
        if payload.get("origin") == "user":
            return
        durable = payload.get("durable") is not False
        if payload.get("kind") == "subagent" and durable:
            return
        details = payload.get("payload") if isinstance(payload.get("payload"), Mapping) else {}
        source = str(payload.get("source_id") or "")
        if payload.get("kind") == "job":
            status = str(details.get("status") or "finished")
            outcome = f"exited {details.get('exit_code')}" if status == "exit" else status.replace("_", " ")
            subject = f"Background job {source} {outcome}"
        else:
            subject = f"{str(payload.get('kind') or 'Inbox').capitalize()} result{f' from {source}' if source else ''}"
        delivery = "continuing automatically" if payload.get("wake") else "delivered with the next turn"
        suffix = "" if durable else " · not saved, kept for this session only"
        self.view.add_notice(f"{subject} · {delivery}{suffix}", "info" if durable else "warning")

    def _on_inbox_failed(self, payload: Mapping[str, Any]) -> None:
        operation = str(payload.get("operation") or "operation")
        message = str(payload.get("message") or "unknown error")
        self.view.add_notice(f"Inbox {operation} failed · {message}", "error")

    def _on_inbox_wake_suppressed(self, payload: Mapping[str, Any]) -> None:
        pending = int(payload.get("pending") or 0) - int(payload.get("inputs") or 0)
        if not pending:
            return
        noun = "result is" if pending == 1 else "results are"
        reason = str(payload.get("reason") or "")
        if reason == "budget":
            why = f"automatic follow-up paused after {payload.get('automatic_runs')} automatic runs"
        else:
            ended = {"cancelled": "was cancelled", "limit_exceeded": "hit a limit"}.get(reason, reason or "stopped")
            why = f"automatic follow-up paused because the last run {ended}"
        self.view.add_notice(f"{pending} background {noun} waiting · {why}; send a message to continue", "warning")

    def _on_waiting_for_children(self, payload: Mapping[str, Any]) -> None:
        count = len(payload.get("child_ids") or [])
        self.state.phase = "waiting"
        self.state.detail = f"waiting for {count} subagent{'s' if count != 1 else ''}"
        self.view.set_working(self.state.detail)

    def _on_subagent_step(self, payload: Mapping[str, Any]) -> None:
        """A child agent began a turn; the subagent card shows its transcript."""
        self.state.detail = f"subagent turn {payload.get('turn') or 1}"

    def _on_config_changed(self, payload: Mapping[str, Any]) -> None:
        approvals = payload.get("approvals")
        mode = approvals.get("mode") if isinstance(approvals, Mapping) else None
        if isinstance(mode, str) and mode:
            self.view.add_notice(f"Approvals · {mode.replace('_', ' ')}")
        addons = payload.get("addons")
        if isinstance(addons, str) and addons:
            self.view.add_notice(addons)

    def _on_plugin_event(self, payload: Mapping[str, Any]) -> None:
        data = payload.get("data")
        widget = data.get("widget") if isinstance(data, Mapping) else None
        if not isinstance(widget, Mapping) or not widget.get("title") or not widget.get("message"):
            return
        label = f"{widget['title']} · {widget['message']}"
        if widget.get("busy"):
            self.view.set_working(label)
        elif widget.get("warning"):
            self.view.add_notice(label, "warning")
        elif widget.get("notify"):
            self.view.add_notice(label, "info")

    def _on_mcp_status(self, payload: Mapping[str, Any]) -> None:
        servers = payload.get("servers")
        if isinstance(servers, list):
            self.view.mcp_status_changed(servers)

    def _on_question_asked(self, payload: Mapping[str, Any]) -> None:
        self.state.phase = "paused"
        self.state.detail = "waiting for user"
        question = str(payload.get("question") or "")
        self.view.add_notice(f"Question · {preview_text(question)}", "warning")
