from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path
from typing import Mapping

from rich.align import Align
from rich.console import Group, RenderableType
from rich.table import Table
from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding
from textual.color import Color as TextualColor
from textual.color import ColorParseError
from textual.containers import Container, Horizontal
from textual.widgets import Static
from textual.worker import get_current_worker

from coding_agent.addons.persistence.stats import (
    DayStats,
    ModelUsage,
    YearStats,
    compute_year_stats,
    ensure_stats,
    format_compact_tokens,
)
from coding_agent.tui.base import ModalBase, ModalCloseButton, ModalScroll, loading_skeleton
from coding_agent.tui.responsive import NARROW_WIDTH
from coding_agent.tui.theme import SYMPHONY_COLORS

_DAY_LABELS = ("M", "T", "W", "T", "F", "S", "S")
NARROW_METRICS_WIDTH = 54
_MONTH_LABELS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
_HEATMAP_FACTORS = (0.28, 0.50, 0.74, 1.0)
_WIDE_THRESHOLD = 112
_TOP_MODELS_LIMIT = 5

_GLYPHS: dict[str, tuple[str, ...]] = {
    "0": (
        "██████",
        "██  ██",
        "██  ██",
        "██  ██",
        "██████",
    ),
    "1": (
        "  ██  ",
        "████  ",
        "  ██  ",
        "  ██  ",
        "██████",
    ),
    "2": (
        "██████",
        "    ██",
        "██████",
        "██    ",
        "██████",
    ),
    "3": (
        "██████",
        "    ██",
        " █████",
        "    ██",
        "██████",
    ),
    "4": (
        "██  ██",
        "██  ██",
        "██████",
        "    ██",
        "    ██",
    ),
    "5": (
        "██████",
        "██    ",
        "██████",
        "    ██",
        "██████",
    ),
    "6": (
        "██████",
        "██    ",
        "██████",
        "██  ██",
        "██████",
    ),
    "7": (
        "██████",
        "    ██",
        "   ██ ",
        "  ██  ",
        "  ██  ",
    ),
    "8": (
        "██████",
        "██  ██",
        "██████",
        "██  ██",
        "██████",
    ),
    "9": (
        "██████",
        "██  ██",
        "██████",
        "    ██",
        "██████",
    ),
    ".": (
        "  ",
        "  ",
        "  ",
        "██",
        "██",
    ),
    "K": (
        "██  ██",
        "██ ██ ",
        "████  ",
        "██ ██ ",
        "██  ██",
    ),
    "M": (
        "██   ██",
        "███ ███",
        "███████",
        "██ █ ██",
        "██   ██",
    ),
    "B": (
        "█████ ",
        "██  ██",
        "█████ ",
        "██  ██",
        "█████ ",
    ),
    "T": (
        "██████",
        "  ██  ",
        "  ██  ",
        "  ██  ",
        "  ██  ",
    ),
}


def render_big_number(label: str, *, color: str, max_width: int) -> list[Text]:
    upper = label.upper()
    if not upper or any(ch not in _GLYPHS for ch in upper):
        return [Text(upper, style=f"bold {color}")]
    rows = ["  ".join(_GLYPHS[ch][row] for ch in upper) for row in range(5)]
    if max((len(row) for row in rows), default=0) > max_width:
        return [Text(upper, style=f"bold {color}")]
    return [Text(row, style=f"bold {color}", no_wrap=True) for row in rows]


def heatmap_level(tokens: int, max_tokens: int) -> int:
    if tokens <= 0 or max_tokens <= 0:
        return 0
    ratio = (tokens / max_tokens) ** 0.5
    if ratio <= 0.25:
        return 1
    if ratio <= 0.50:
        return 2
    if ratio <= 0.75:
        return 3
    return 4


def heatmap_palette(colors: Mapping[str, str]) -> tuple[str, str, str, str]:
    bg_raw = colors.get("background", "")
    accent_raw = colors.get("accent", "")
    if bg_raw.startswith("#") and accent_raw.startswith("#"):
        try:
            bg = TextualColor.parse(bg_raw)
            fg = TextualColor.parse(accent_raw)
            return tuple(bg.blend(fg, factor).hex for factor in _HEATMAP_FACTORS)  # type: ignore[return-value]
        except ColorParseError:
            pass
    return (
        colors.get("edge", "bright_black"),
        colors.get("muted", "bright_black"),
        colors.get("function", "blue"),
        colors.get("accent", "bright_magenta"),
    )


def render_heatmap(stats: YearStats, *, width: int, colors: Mapping[str, str]) -> tuple[list[Text], int]:
    first_day = date(stats.year, 1, 1)
    last_day = date(stats.year, 12, 31)
    start_monday = first_day - timedelta(days=first_day.weekday())
    weeks = ((last_day - start_monday).days // 7) + 1
    step = 2 if width >= _WIDE_THRESHOLD else 1
    label_prefix_width = 3
    grid_width = label_prefix_width + weeks * step

    first_week = 0
    if grid_width > width:
        visible = max(width - label_prefix_width, 1)
        last_shown = min(max(date.today(), first_day), last_day)
        end_week = (last_shown - start_monday).days // 7 + 1
        first_week = max(end_week - visible, 0)
        weeks = min(weeks, first_week + visible)
        grid_width = label_prefix_width + (weeks - first_week)

    month_positions: list[tuple[int, str]] = []
    for month in range(1, 13):
        month_start = date(stats.year, month, 1)
        col = (month_start - start_monday).days // 7
        month_positions.append((col, _MONTH_LABELS[month - 1]))

    header_chars = [" "] * grid_width
    cursor = -1
    for col, label in month_positions:
        pos = label_prefix_width + (col - first_week) * step
        if col < first_week or pos <= cursor or pos + len(label) > grid_width:
            continue
        for idx, ch in enumerate(label):
            header_chars[pos + idx] = ch
        cursor = pos + len(label)

    muted = colors["muted"]
    subtext = colors["subtext"]
    inactive_color = colors["edge"] if colors["edge"] != colors["background"] else muted
    shades = heatmap_palette(colors)
    max_tokens = max(stats.daily_tokens.values(), default=0)

    first_ordinal = first_day.toordinal()
    last_ordinal = last_day.toordinal()
    start_ordinal = start_monday.toordinal()
    lines: list[Text] = [Text("".join(header_chars).rstrip(), style=subtext, no_wrap=True)]
    for weekday in range(7):
        row = Text(no_wrap=True)
        row.append(f"{_DAY_LABELS[weekday]}  ", style=subtext)
        for week in range(first_week, weeks):
            cell_ordinal = start_ordinal + week * 7 + weekday
            pad = " " if step == 2 else ""
            if cell_ordinal < first_ordinal or cell_ordinal > last_ordinal:
                row.append(" " * step)
                continue
            cell_day = date.fromordinal(cell_ordinal)
            tokens = stats.daily_tokens.get(cell_day, 0)
            level = heatmap_level(tokens, max_tokens)
            if level == 0:
                row.append("·" + pad, style=inactive_color)
            else:
                row.append("■" + pad, style=shades[level - 1])
        lines.append(row)
    return lines, grid_width


def render_stats_header_brand(colors: Mapping[str, str] | None = None) -> Text:
    c = SYMPHONY_COLORS if colors is None else colors
    brand = Text(no_wrap=True)
    brand.append("symphony", style=f"bold {c['foreground']}")
    brand.append(" / ", style=c["muted"])
    brand.append("stats", style=f"bold {c['foreground']}")
    return brand


def render_stats_header_period(
    stats: YearStats,
    colors: Mapping[str, str] | None = None,
    *,
    short: bool = False,
) -> Text:
    c = SYMPHONY_COLORS if colors is None else colors
    year_index = stats.available_years.index(stats.year) if stats.year in stats.available_years else 0
    has_prev = year_index > 0
    has_next = year_index < len(stats.available_years) - 1
    period = Text(no_wrap=True)
    if has_prev:
        period.append("‹ ", style=c["muted"])
    period.append(str(stats.year) if short else f"Jan – Dec {stats.year}", style=c["subtext"])
    if has_next:
        period.append(" ›", style=c["muted"])
    return period


def render_models_section(
    models: tuple[ModelUsage, ...],
    *,
    width: int,
    colors: Mapping[str, str],
) -> RenderableType | None:
    if not models:
        return None
    shown = models[:_TOP_MODELS_LIMIT]
    bar_width = max(12, min(28, width // 4))
    max_share = max((item.share for item in shown), default=1.0) or 1.0
    filled_color = colors["accent"]
    track_color = colors["edge"] if colors["edge"] != colors["background"] else colors["muted"]

    table = Table.grid(expand=True, padding=(0, 1))
    table.width = width
    table.add_column(ratio=1, no_wrap=True, overflow="ellipsis")
    compact = width < NARROW_METRICS_WIDTH
    if not compact:
        table.add_column(width=bar_width, no_wrap=True)
    table.add_column(justify="right", no_wrap=True)
    table.add_column(justify="right", width=4, no_wrap=True)

    for item in shown:
        provider, sep, name = item.model_id.partition(":")
        label = Text(no_wrap=True, overflow="ellipsis")
        label.append(name if sep else item.model_id, style=colors["foreground"])
        if sep and provider and not compact:
            label.append(f"  {provider}", style=colors["muted"])

        filled = max(1, round((item.share / max_share) * bar_width))
        bar = Text(no_wrap=True)
        bar.append("━" * filled, style=filled_color)
        if filled < bar_width:
            bar.append("─" * (bar_width - filled), style=track_color)

        tokens_text = Text(format_compact_tokens(item.tokens), style=f"bold {colors['foreground']}", no_wrap=True)
        pct = round(item.share * 100)
        pct_text = Text(f"{pct}%", style=colors["subtext"], no_wrap=True)
        table.add_row(label, *(() if compact else (bar,)), tokens_text, pct_text)

    title = Text("MOST USED MODELS", style=colors["subtext"], no_wrap=True)
    return Align.center(Group(title, Text(""), table))


def render_stats_view(
    stats: YearStats,
    *,
    width: int,
    colors: Mapping[str, str] | None = None,
    include_header: bool = True,
) -> RenderableType:
    c = SYMPHONY_COLORS if colors is None else colors
    inner_width = max(24, width)

    compact_tokens = format_compact_tokens(stats.total_tokens)
    hero_lines = render_big_number(compact_tokens, color=c["foreground"], max_width=inner_width)
    hero_block = Group(
        *(Align.center(line) for line in hero_lines),
        Text(""),
        Align.center(Text("TOKENS", style=c["subtext"])),
    )

    heatmap_lines, grid_width = render_heatmap(stats, width=inner_width, colors=c)
    heatmap_block = Align.center(Group(*heatmap_lines))

    compact = inner_width < NARROW_METRICS_WIDTH
    metrics_width = min(inner_width, max(grid_width, NARROW_METRICS_WIDTH))
    metrics = Table.grid(expand=True)
    metrics.width = metrics_width
    for _ in range(3):
        metrics.add_column(ratio=1, justify="center", no_wrap=True)

    streak_unit = "day" if stats.best_streak == 1 else "days"
    values = (
        (f"{stats.best_streak:,} {streak_unit}", "best streak"),
        (f"{stats.active_days:,}", "active days"),
        (f"{stats.sessions:,}", "sessions"),
    )
    if compact:
        metrics = Table.grid(expand=True)
        metrics.width = metrics_width
        metrics.add_column(ratio=1, no_wrap=True)
        metrics.add_column(justify="right", no_wrap=True)
        for value, label in values:
            metrics.add_row(Text(label, style=c["subtext"]), Text(value, style=f"bold {c['foreground']}"))
    else:
        metrics.add_row(*(_metric_cell(value, label, c) for value, label in values))
    metrics_block = Align.center(metrics)

    blocks: list[RenderableType] = []
    if include_header:
        header = Table.grid(expand=True)
        header.add_column(ratio=1, justify="left", no_wrap=True)
        header.add_column(justify="right", no_wrap=True)
        header.add_row(render_stats_header_brand(c), render_stats_header_period(stats, c))
        blocks.extend([header, Text("")])
    blocks.extend([
        Text(""),
        hero_block,
        Text(""),
        Text(""),
        heatmap_block,
        Text(""),
        Text(""),
        metrics_block,
    ])
    models_block = render_models_section(stats.top_models, width=metrics_width, colors=c)
    if models_block is not None:
        blocks.extend([Text(""), Text(""), models_block])
    return Group(*blocks)


def _metric_cell(value: str, label: str, colors: Mapping[str, str]) -> Text:
    cell = Text(justify="center")
    cell.append(value, style=f"bold {colors['foreground']}")
    cell.append("\n")
    cell.append(label, style=colors["subtext"])
    return cell


class StatsModal(ModalBase[None]):
    CSS = """
    StatsModal {
        align: center middle;
        background: $palette-background 65%;
    }
    #stats-pane {
        width: 96%;
        max-width: 122;
        height: auto;
        max-height: 92%;
        padding: 1 3;
        background: $palette-background;
        border: round $palette-panel-edge-focus;
        color: $palette-foreground;
    }
    #stats-header {
        height: 2;
        width: 100%;
    }
    #stats-title {
        width: 1fr;
        height: 1;
    }
    #stats-period {
        width: auto;
        height: 1;
        padding-right: 2;
    }
    #stats-header #modal-close {
        width: auto;
        height: 1;
        color: $palette-subtext;
    }
    #stats-header #modal-close:focus {
        color: $palette-accent;
    }
    #stats-scroll {
        width: 100%;
        height: auto;
        max-height: 1fr;
        scrollbar-size: 1 1;
        scrollbar-color: $palette-panel-edge-focus;
    }
    #stats-body {
        width: 100%;
        height: auto;
    }
    #stats-footer {
        width: 100%;
        height: auto;
        padding-top: 1;
        color: $palette-muted;
        text-align: center;
    }
    """

    BINDINGS = [
        Binding("escape", "close_modal", "Close", show=False, priority=True),
        Binding("left", "prev_year", "Previous year", show=False),
        Binding("right", "next_year", "Next year", show=False),
        Binding("[", "prev_year", "Previous year", show=False),
        Binding("]", "next_year", "Next year", show=False),
        Binding("h", "prev_year", "Previous year", show=False),
        Binding("l", "next_year", "Next year", show=False),
    ]

    def __init__(
        self,
        *,
        year: int | None = None,
        stats_file: Path | None = None,
        days: Mapping[date, DayStats] | None = None,
    ) -> None:
        super().__init__()
        self._requested_year = year
        self._stats_file = stats_file
        self._days: dict[date, DayStats] | None = dict(days) if days is not None else None
        self._stats: YearStats | None = None

    def compose(self) -> ComposeResult:
        with Container(id="stats-pane", classes="modal-pane"):
            with Horizontal(id="stats-header"):
                yield Static(render_stats_header_brand(), id="stats-title")
                yield Static("", id="stats-period")
                yield ModalCloseButton("Esc", id="modal-close")
            with ModalScroll(id="stats-scroll"):
                yield Static(loading_skeleton("Loading usage stats…"), id="stats-body")
            yield Static("Esc close", id="stats-footer", markup=False)

    def on_mount(self) -> None:
        self.query_one("#stats-scroll").focus()
        if self._days is not None:
            self._apply_days(self._days)
            return
        self.run_worker(self._load_days, thread=True, exclusive=True, group="stats-load")

    def on_resize(self) -> None:
        self._render_current()

    def restyle(self) -> None:
        self._render_current()

    def _load_days(self) -> None:
        days = ensure_stats(self._stats_file)
        if not get_current_worker().is_cancelled and self.is_attached:
            self.app.call_from_thread(self._apply_days, days)

    def _apply_days(self, days: dict[date, DayStats]) -> None:
        self._days = days
        self._stats = compute_year_stats(days, year=self._requested_year)
        self._render_current()

    def _render_current(self) -> None:
        if self._stats is None or not self.is_attached:
            return
        self.query_one("#stats-title", Static).update(render_stats_header_brand())
        self.query_one("#stats-period", Static).update(
            render_stats_header_period(self._stats, short=self.size.width < NARROW_WIDTH)
        )
        body = self.query_one("#stats-body", Static)
        width = body.content_size.width or max(24, self.size.width - 12)
        body.update(render_stats_view(self._stats, width=width, include_header=False))
        hint = "← → year   ·   ↑↓ scroll   ·   Esc close" if len(self._stats.available_years) > 1 else "↑↓ scroll   ·   Esc close"
        self.query_one("#stats-footer", Static).update(hint)

    def action_prev_year(self) -> None:
        self._shift_year(-1)

    def action_next_year(self) -> None:
        self._shift_year(1)

    def _shift_year(self, delta: int) -> None:
        if self._stats is None or self._days is None:
            return
        years = self._stats.available_years
        if self._stats.year not in years:
            return
        index = years.index(self._stats.year) + delta
        if 0 <= index < len(years):
            self._stats = compute_year_stats(self._days, year=years[index])
            self._render_current()
