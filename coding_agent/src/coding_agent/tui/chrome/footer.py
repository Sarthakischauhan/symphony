from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Optional

from core_ai.models.pricing import format_cost
from rich.console import Console, ConsoleOptions, RenderResult
from rich.table import Table
from rich.text import Text
from textual import events
from textual.message import Message
from textual.widgets import Static

from coding_agent.tui.responsive import NARROW_WIDTH
from coding_agent.tui.theme import SYMPHONY_COLORS

if TYPE_CHECKING:
    from coding_agent.tui.events import RunMetrics, UiRunState


SEGMENT_SEPARATOR = "   |   "

IDLE_HINT = "esc cancel"

QUESTION_HINT = "↵ approve   ↑↓ choose   esc deny"

MIN_USAGE_WIDTH = 16

CONTEXT_WARN = 70

CONTEXT_CRITICAL = 85


def session_cost_label(metrics: RunMetrics) -> str:
    return format_cost(metrics.session_cost)


def footer_hint(*, question_pending: bool, metrics: RunMetrics | None = None) -> str:
    if question_pending:
        return QUESTION_HINT
    if metrics is None:
        return format_cost(0)
    return session_cost_label(metrics)


def context_percent(metrics: RunMetrics) -> Optional[int]:
    utilization = metrics.utilization
    if utilization is None and metrics.context_limit:
        if metrics.context_left is not None:
            utilization = 1 - (metrics.context_left / metrics.context_limit)
        else:
            tokens = metrics.tokens_used or metrics.cumulative_tokens or metrics.total_tokens
            utilization = tokens / metrics.context_limit
    if utilization is None:
        return None
    return round(max(0.0, min(utilization, 1.0)) * 100)


def cache_hit_percent(metrics: RunMetrics) -> Optional[int]:
    if metrics.cacheable_tokens <= 0:
        return None
    return round(min(metrics.cache_read_tokens / metrics.cacheable_tokens, 1.0) * 100)


def cache_label(metrics: RunMetrics) -> str:
    percent = cache_hit_percent(metrics)
    return f"{percent}% cache" if percent is not None else ""


def footer_segments(state: UiRunState, *, hint: str) -> tuple[str, ...]:
    metrics = state.metrics
    percent = context_percent(metrics)
    label = f"{percent}% context" if percent is not None else "context unknown"
    right = session_cost_label(metrics) if hint == IDLE_HINT else hint
    return (label, _context_count(metrics), right)


def context_bar(state: UiRunState, *, width: int = 18) -> Text:
    metrics = state.metrics
    percent = context_percent(metrics) or 0
    filled = round(max(0, min(percent, 100)) * width / 100)
    tokens = metrics.tokens_used or metrics.total_tokens or metrics.cumulative_tokens
    limit = metrics.context_limit
    count = f"{tokens:,}/{limit:,}" if limit is not None else f"{tokens:,}"
    result = Text()
    if percent >= CONTEXT_CRITICAL:
        fill = SYMPHONY_COLORS["keyword"]
    elif percent >= CONTEXT_WARN:
        fill = SYMPHONY_COLORS["number"]
    else:
        fill = SYMPHONY_COLORS["accent"]
    result.append("█" * filled, style=fill)
    result.append("░" * (width - filled), style=SYMPHONY_COLORS["muted_dim"])
    result.append(f" {count}")
    return result


def phase_label(state: UiRunState) -> str:
    if state.phase == "idle":
        return ""
    labels = {
        "thinking": "thinking",
        "streaming": "streaming",
        "tool": "tool",
        "paused": "paused",
    }
    return labels.get(state.phase, "working")


@dataclass(frozen=True)
class ResponsiveFooter:
    state: UiRunState
    hint: str
    workspace: str = ""

    def __rich_console__(
        self,
        _console: Console,
        options: ConsoleOptions,
    ) -> RenderResult:
        yield self._table(max(options.max_width, 1))

    def _usage(self, *, meter: bool, count: bool, cache: bool) -> Text:
        percent = context_percent(self.state.metrics)
        label = f"{percent}% context" if percent is not None else "context unknown"
        usage = Text(label, style=SYMPHONY_COLORS["foreground"], no_wrap=True)
        if meter and percent is not None:
            usage.append(SEGMENT_SEPARATOR, style=SYMPHONY_COLORS["edge"])
            usage.append_text(context_bar(self.state))
        elif count and percent is not None:
            usage.append(" ")
            usage.append(_context_count(self.state.metrics))
        hit = cache_label(self.state.metrics)
        if cache and hit:
            usage.append(SEGMENT_SEPARATOR, style=SYMPHONY_COLORS["edge"])
            usage.append(hit, style=SYMPHONY_COLORS["foreground"])
        return usage

    def _table(self, width: int) -> Table:
        gap = 3
        hint = self.hint
        if width - len(hint) - gap < MIN_USAGE_WIDTH:
            hint = hint.replace("↑↓ choose   ", "").replace("   ", "  ")
        available = max(width - len(hint) - gap, 1)
        narrow = width < NARROW_WIDTH
        candidates = () if narrow else (
            self._usage(meter=True, count=True, cache=True),
            self._usage(meter=False, count=True, cache=True),
            self._usage(meter=False, count=False, cache=True),
            self._usage(meter=False, count=True, cache=False),
        )
        usage = next(
            (option for option in candidates if len(option.plain) <= available),
            self._usage(meter=False, count=False, cache=False),
        )

        prefix = Text(no_wrap=True)
        phase = phase_label(self.state)
        phase_cost = (len(phase) + 3) if phase else 0
        remaining = available - len(usage.plain) - len(SEGMENT_SEPARATOR) - phase_cost
        if phase and remaining >= 0:
            prefix.append(phase, style=_phase_style(self.state.phase))
        if self.workspace and not narrow and remaining >= 8:
            if prefix.plain:
                prefix.append(SEGMENT_SEPARATOR, style=SYMPHONY_COLORS["edge"])
            prefix.append(self.workspace, style=SYMPHONY_COLORS["muted"])

        table = Table.grid(expand=True, padding=0)
        if prefix.plain:
            table.add_column(ratio=1, overflow="ellipsis", no_wrap=True)
            table.add_column(no_wrap=True)
            table.add_column(no_wrap=True)
        else:
            table.add_column(ratio=1, overflow="ellipsis", no_wrap=True)
        table.add_column(justify="right", overflow="ellipsis", no_wrap=True)
        right = Text(
            f"{gap * ' '}{hint}",
            style=SYMPHONY_COLORS["subtext"],
            overflow="ellipsis",
            no_wrap=True,
        )
        if prefix.plain:
            separator = Text(SEGMENT_SEPARATOR, style=SYMPHONY_COLORS["edge"])
            table.add_row(prefix, separator, usage, right)
        else:
            table.add_row(usage, right)
        return table


def render_footer(
    state: UiRunState,
    *,
    hint: str,
    workspace: str = "",
) -> ResponsiveFooter:
    if hint == IDLE_HINT:
        hint = session_cost_label(state.metrics)
    return ResponsiveFooter(state=state, hint=hint, workspace=workspace)


class StatusBar(Static):
    class CostBreakdownRequested(Message):
        pass

    class ContextClicked(Message):
        pass

    def on_click(self, event: events.Click) -> None:
        hint = self._hint_text()
        if self._over_context(event.x - self.styles.gutter.left, hint):
            event.stop()
            self.post_message(self.ContextClicked())
            return
        if not hint.startswith("$"):
            return
        if event.x < self.content_size.width - len(hint) - 4:
            return
        event.stop()
        self.post_message(self.CostBreakdownRequested())

    def _over_context(self, x: int, hint: str) -> bool:
        line = self.render_line(0).text
        word = line.rfind("context")
        start = line.rfind("  ", 0, word) + 1
        return word >= 0 and start <= x < len(line.rstrip()) - len(hint)

    def _hint_text(self) -> str:
        renderable = self.content
        return renderable.hint if isinstance(renderable, ResponsiveFooter) else ""


def _context_count(metrics: RunMetrics) -> str:
    tokens = metrics.tokens_used or metrics.total_tokens or metrics.cumulative_tokens
    if metrics.context_limit is not None:
        return f"{tokens:,}/{metrics.context_limit:,}"
    return f"{tokens:,}" if tokens else "—"


def _phase_style(phase: str) -> str:
    if phase == "paused":
        return f"bold {SYMPHONY_COLORS['keyword']}"
    if phase == "tool":
        return f"bold {SYMPHONY_COLORS['number']}"
    if phase == "thinking":
        return f"bold {SYMPHONY_COLORS['function']}"
    return f"bold {SYMPHONY_COLORS['string']}"
