"""Skeleton placeholders: muted bars that hold the shape of content still loading.

A skeleton stands where rows will appear, so the layout does not jump when the
data lands and the user can see that something is on its way rather than
missing. Bars are drawn in the theme's ``overlay`` color with a soft highlight
that sweeps across them while they wait.

Two entry points share one look:

- ``skeleton_bar`` returns a Rich ``Text``. Widgets that draw their own Rich
  renderables (the welcome card) place bars inside them and advance ``step``
  from their own timer.
- ``Skeleton`` is a widget for a region that only waits. Mount it where the
  content will go and remove it, or replace it, when the content arrives.

Colors are read at render time, so a skeleton follows a live theme switch.
Set ``SYMPHONY_REDUCED_MOTION=1`` to keep the bars still.
"""

from __future__ import annotations

import math
import os
from collections.abc import Sequence
from functools import lru_cache

from rich.color import Color, blend_rgb
from rich.console import Group, RenderableType
from rich.style import Style
from rich.text import Text
from textual.timer import Timer
from textual.widgets import Static

from coding_agent.tui.theme import SYMPHONY_COLORS

# An upper half block: as tall as text, and the empty lower half leaves a gap
# between rows, where a full block would merge stacked rows into one slab.
BAR = "▀"
SKELETON_SECONDS = 0.07
# Cells the highlight covers, and the run of plain cells before it comes round again.
SWEEP_WIDTH = 10
SWEEP_REST = 24
# Highlight strength at its center, as a blend from ``overlay`` toward ``subtext``.
SWEEP_PEAK = 0.45
# Distinct highlight strengths. Quantizing keeps the number of styles small.
SWEEP_LEVELS = 6
# Row widths, as fractions of the space given, cycled down a block of rows.
ROW_WIDTHS = (0.92, 0.68, 0.81, 0.55, 0.74)


def reduced_motion() -> bool:
    return os.environ.get("SYMPHONY_REDUCED_MOTION", "").strip().lower() not in ("", "0", "false", "no")


def skeleton_bar(width: int, step: int = 0, *, offset: int = 0, span: int | None = None) -> Text:
    """One bar ``width`` cells wide with the highlight at ``step``.

    ``offset`` delays the highlight on this bar; give each row of a block its
    own offset and the sweep runs down the block on a diagonal. ``span`` is the
    width the highlight crosses, the bar's own by default; bars of one block
    share it so their sweeps keep the same period and stay in step.
    """
    text = Text(no_wrap=True, overflow="crop")
    if width <= 0:
        return text
    styles = _styles(SYMPHONY_COLORS.get("overlay", "#262626"), SYMPHONY_COLORS.get("subtext", "#a3a3a3"))
    cycle = SWEEP_WIDTH + SWEEP_REST + max(width, span or 0)
    # The highlight enters from the left edge and leaves past the right one.
    center = (step - offset) % cycle - SWEEP_WIDTH / 2
    run_level, run_length = -1, 0
    for cell in range(width):
        level = _level(abs(cell - center))
        if level != run_level and run_length:
            text.append(BAR * run_length, style=styles[run_level])
            run_length = 0
        run_level = level
        run_length += 1
    text.append(BAR * run_length, style=styles[run_level])
    return text


def skeleton_rows(width: int, rows: int, step: int = 0, *, widths: Sequence[float] = ROW_WIDTHS) -> list[Text]:
    """``rows`` bars of varied length that fit in ``width``, one per line."""
    return [
        skeleton_bar(max(1, round(width * widths[row % len(widths)])), step, offset=row * 2, span=width)
        for row in range(rows)
    ]


def _level(distance: float) -> int:
    half = SWEEP_WIDTH / 2
    if distance >= half:
        return 0
    # Cosine falloff: bright at the center, easing to nothing at the edges.
    strength = (1 + math.cos(math.pi * distance / half)) / 2
    return max(0, min(SWEEP_LEVELS, round(strength * SWEEP_LEVELS)))


@lru_cache(maxsize=16)
def _styles(base: str, shine: str) -> tuple[Style, ...]:
    try:
        start = Color.parse(base).get_truecolor()
        end = Color.parse(shine).get_truecolor()
    except Exception:  # noqa: BLE001 - a malformed theme color draws plain bars
        return (Style(color=base),) * (SWEEP_LEVELS + 1)
    return tuple(
        Style(color=Color.from_triplet(blend_rgb(start, end, SWEEP_PEAK * level / SWEEP_LEVELS)))
        for level in range(SWEEP_LEVELS + 1)
    )


class Skeleton(Static):
    """A block of placeholder rows that shimmers until it is removed.

    ``rows`` sets the height. ``widths`` sets each row's length as a fraction
    of the widget's width and is cycled when there are more rows than widths.
    """

    DEFAULT_CSS = """
    Skeleton {
        height: auto;
        background: transparent;
    }
    """

    def __init__(
        self,
        rows: int = 3,
        *,
        widths: Sequence[float] = ROW_WIDTHS,
        name: str | None = None,
        id: str | None = None,
        classes: str | None = None,
    ) -> None:
        super().__init__("", name=name, id=id, classes=classes)
        self.rows = max(1, rows)
        self.widths = tuple(widths) or ROW_WIDTHS
        self.step = 0
        self._timer: Timer | None = None

    def on_mount(self) -> None:
        if not reduced_motion():
            self._timer = self.set_interval(SKELETON_SECONDS, self._advance)

    def on_unmount(self) -> None:
        if self._timer is not None:
            self._timer.stop()
            self._timer = None

    def _advance(self) -> None:
        self.step += 1
        self.refresh()

    def render(self) -> RenderableType:
        width = self.content_size.width or self.size.width or 40
        return Group(*skeleton_rows(width, self.rows, self.step, widths=self.widths))


__all__ = ["BAR", "Skeleton", "reduced_motion", "skeleton_bar", "skeleton_rows"]
