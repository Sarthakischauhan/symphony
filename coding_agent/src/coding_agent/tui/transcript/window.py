"""Transcript virtualization: only rows near the viewport are mounted.

A long session would otherwise mount, style and measure every row on resume
and on every layout. Rows away from the viewport wait, unmounted, in
``ParkedRows`` spacers. A spacer's height is the sum of its rows' heights (an
estimate until a row has been shown), so the scroll range and scrollbar stay
those of the whole transcript.

``TranscriptScroll.reconcile`` runs after scrolls, resizes and new rows:

- rows within ``MARGIN_SCREENS`` viewport heights of the viewport are mounted
  at once;
- ``PARK_DELAY_S`` after scrolling stops, remount-safe rows beyond
  ``PARK_SCREENS`` viewport heights are parked again (the gap between the two
  keeps a row from flickering in and out);
- a row in view keeps its screen position when estimates above it are wrong.

Only rows whose state lives in the widget object (messages, notices, run
summaries) park after they have been shown. Every other row (runs, tool
cards) can wait in a spacer until it is first shown and then stays mounted.
"""

from __future__ import annotations

from typing import Iterable, Optional, Sequence

from textual.widget import Widget

from coding_agent.tui.transcript.messages import (
    USER_PROMPT_GUTTER,
    AssistantMessage,
    Notice,
    RunSummary,
    UserMessage,
)

# Rows within one viewport height above and below the viewport stay mounted.
MARGIN_SCREENS = 1
# Shown rows park again only beyond two viewport heights, so a small scroll
# back and forth never unmounts and remounts the same row.
PARK_SCREENS = 2
# Shown rows park this long after scrolling stops: pruning stays off the
# scroll path, and a jump away and straight back finds its rows mounted.
PARK_DELAY_S = 0.5
# The blank row that ``$space-block`` puts between transcript blocks.
ROW_GAP = 1
# Estimate for a row with no text to wrap (a run or a tool card) until shown.
UNKNOWN_ROW_HEIGHT = 3
# Width assumed before the transcript has been laid out once.
FALLBACK_WIDTH = 80

DEFERRABLE_ROWS = (UserMessage, AssistantMessage, Notice, RunSummary)


def remount_safe(row: Widget) -> bool:
    """A shown row may be unmounted and mounted again without losing state."""
    if isinstance(row, AssistantMessage):
        return not row.streaming
    return isinstance(row, (UserMessage, Notice, RunSummary))


def row_text(row: Widget) -> Optional[tuple[str, int]]:
    """The text a row wraps and the cells its gutter takes, when it is text."""
    if isinstance(row, UserMessage):
        return row.message_text, USER_PROMPT_GUTTER
    if isinstance(row, AssistantMessage):
        return row.message_text, USER_PROMPT_GUTTER
    if isinstance(row, Notice):
        return row.message_text, USER_PROMPT_GUTTER
    if isinstance(row, RunSummary):
        return f"{row.label}\n{row.summary}", USER_PROMPT_GUTTER
    return None


def estimated_height(row: Widget, width: int) -> int:
    """Rows a never-shown row should take at ``width`` cells, gap included."""
    text = row_text(row)
    if text is None:
        return UNKNOWN_ROW_HEIGHT
    body, gutter = text
    columns = max(width - gutter, 1)
    lines = sum(max(1, -(-len(line) // columns)) for line in body.splitlines() or [""])
    return lines + ROW_GAP


def tail_start(rows: Sequence[Widget], width: int, budget: int) -> int:
    """Index of the first row of the shortest tail of ``rows`` that fills ``budget`` lines."""
    start = len(rows)
    used = 0
    while start > 0 and used < budget:
        start -= 1
        used += estimated_height(rows[start], width)
    return start


class ParkedRows(Widget):
    """A blank stand-in, as tall as the unmounted rows it holds, in their place."""

    DEFAULT_CSS = """
    ParkedRows {
        width: 100%;
        height: 0;
    }
    """

    def __init__(self, rows: Iterable[Widget] = (), heights: Iterable[int] = ()) -> None:
        super().__init__(classes="parked-rows")
        self.rows: list[Widget] = []
        self.heights: list[int] = []
        self.hold(rows, heights)

    def render(self) -> str:
        return ""

    def hold(self, rows: Iterable[Widget], heights: Iterable[int], *, front: bool = False) -> None:
        """Take more rows at the end (or the front) and grow to fit them."""
        rows, heights = list(rows), list(heights)
        if front:
            self.rows[:0], self.heights[:0] = rows, heights
        else:
            self.rows.extend(rows)
            self.heights.extend(heights)
        self.styles.height = sum(self.heights)

    def release(self, start: int, stop: int) -> tuple[list[Widget], list[Widget], list[int]]:
        """Hand back rows ``start:stop`` and the rows before them; keep the rows after."""
        before, shown = self.rows[:start], self.rows[start:stop]
        before_heights = self.heights[:start]
        self.rows, self.heights = self.rows[stop:], self.heights[stop:]
        self.styles.height = sum(self.heights)
        return before, shown, before_heights

    def span(self, top: int, near_top: float, near_bottom: float) -> Optional[tuple[int, int]]:
        """Indexes of held rows inside ``near_top..near_bottom`` when this spacer starts at ``top``."""
        first: Optional[int] = None
        stop = 0
        y = top
        for index, height in enumerate(self.heights):
            if y + height > near_top and y < near_bottom:
                if first is None:
                    first = index
                stop = index + 1
            y += height
        return None if first is None else (first, stop)

    def ready(self, start: int, stop: int) -> bool:
        """Every row in ``start:stop`` has finished leaving the DOM and can mount."""
        return all(row.parent is None for row in self.rows[start:stop])
