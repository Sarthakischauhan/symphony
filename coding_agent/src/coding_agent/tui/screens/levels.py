"""One-line sliders above the composer: reasoning effort and the compaction threshold."""

from __future__ import annotations

from rich.text import Text
from textual import events
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Vertical
from textual.message import Message
from textual.widgets import Static

from coding_agent.commands.catalog import DEFAULT_COMPACTION, DEFAULT_EFFORT, LevelOption
from coding_agent.tui.base import ModalBase
from coding_agent.tui.theme import SYMPHONY_COLORS

MAX_CELL = 12
MIN_CELL = 4


class LevelSlider(Static):
    class Picked(Message):
        def __init__(self, index: int) -> None:
            self.index = index
            super().__init__()

    def __init__(self, levels: tuple[LevelOption, ...], selected: int | None, ends: tuple[str, str]) -> None:
        self.levels = levels
        self.selected = selected
        self.ends = ends
        super().__init__(id="level-slider")

    def on_resize(self) -> None:
        self.redraw()

    def show(self, selected: int | None) -> None:
        self.selected = selected
        self.redraw()

    def redraw(self) -> None:
        self.update(self.track(max(self.content_size.width, 1)))

    def cell(self, width: int) -> int:
        return max(MIN_CELL, min(MAX_CELL, width // len(self.levels)))

    def track(self, width: int) -> Text:
        colors = SYMPHONY_COLORS
        cell = self.cell(width)
        span = cell * len(self.levels)
        low, high = self.ends
        ends = Text(low, style=colors["muted"])
        ends.append(high.rjust(span - len(low)))
        rail, names = Text(), Text()
        named = all(len(level.id) < cell for level in self.levels)
        for index, level in enumerate(self.levels):
            reached = self.selected is not None and index <= self.selected
            line = colors["accent"] if reached else colors["edge"]
            after = colors["accent"] if self.selected is not None and index < self.selected else colors["edge"]
            left = (cell - 1) // 2
            rail.append("━" * left, style=line)
            if index == self.selected:
                rail.append("●", style=f"bold {colors['accent']}")
            else:
                rail.append("┿", style=line)
            rail.append("━" * (cell - left - 1), style=after)
            chosen = f"bold {colors['foreground']}" if index == self.selected else colors["muted"]
            names.append(level.id[: cell - 1].center(cell - 1) + " ", style=chosen)
        return Text("\n", no_wrap=True).join([ends, rail, names] if named else [ends, rail])

    def on_click(self, event: events.Click) -> None:
        index = event.x // self.cell(self.content_size.width)
        if 0 <= index < len(self.levels):
            event.stop()
            self.post_message(self.Picked(index))


class LevelPickerScreen(ModalBase[str | None]):
    """Returns the chosen level id, or ``None`` when nothing changed."""

    TITLE_TEXT = ""
    ENDS = ("", "")
    DEFAULT_NAME = "default"

    BINDINGS = [
        Binding("left,h", "step(-1)", "Lower", show=False),
        Binding("right,l", "step(1)", "Higher", show=False),
        Binding("d", "use_default", "Default", show=False),
        Binding("enter", "apply", "Apply", show=False),
        *[Binding(str(number), f"pick({number - 1})", show=False) for number in range(1, 10)],
    ]

    def __init__(self, levels: tuple[LevelOption, ...], default: LevelOption, current: str, subject: str) -> None:
        super().__init__()
        self._levels = levels
        self._default = default
        self._current = current
        self._subject = subject
        self._selected = self._index(current)

    @property
    def choice(self) -> LevelOption:
        return self._default if self._selected is None else self._levels[self._selected]

    def compose(self) -> ComposeResult:
        with Vertical(id="level-pane"):
            yield Static(self._title(), id="level-title", markup=False)
            yield LevelSlider(self._levels, self._selected, self.ENDS)
            yield Static(self._detail(), id="level-detail", markup=False)
            yield Static(self._hint(wide=True), id="level-hint", markup=False)

    def on_resize(self, event: events.Resize) -> None:
        self.query_one("#level-hint", Static).update(self._hint(wide=event.size.width >= 74))

    def on_level_slider_picked(self, event: LevelSlider.Picked) -> None:
        self.action_pick(event.index)

    def action_step(self, offset: int) -> None:
        if self._selected is None:
            self._select((len(self._levels) - 1) // 2)
            return
        self._select(min(max(self._selected + offset, 0), len(self._levels) - 1))

    def action_pick(self, index: int) -> None:
        if index < len(self._levels):
            self._select(index)

    def action_use_default(self) -> None:
        self._select(self._index(self._default.id))

    def action_apply(self) -> None:
        self.dismiss(None if self.choice.id == self._current else self.choice.id)

    def _index(self, level_id: str) -> int | None:
        return next((index for index, level in enumerate(self._levels) if level.id == level_id), None)

    def _select(self, selected: int | None) -> None:
        self._selected = selected
        self.query_one(LevelSlider).show(selected)
        self.query_one("#level-detail", Static).update(self._detail())

    def _hint(self, *, wide: bool) -> str:
        if wide:
            return f"←/→ adjust  ·  d {self.DEFAULT_NAME}  ·  Enter apply  ·  Esc cancel"
        return "←/→  ·  d default  ·  Enter  ·  Esc"

    def _title(self) -> Text:
        title = Text(self.TITLE_TEXT, style=f"bold {SYMPHONY_COLORS['foreground']}", no_wrap=True, overflow="ellipsis")
        title.append(f"  {self._subject}", style=f"not bold {SYMPHONY_COLORS['muted']}")
        return title

    def _detail(self) -> Text:
        choice = self.choice
        detail = Text(choice.label, style=f"bold {SYMPHONY_COLORS['accent']}")
        detail.append(f"  {choice.description}", style=f"not bold {SYMPHONY_COLORS['subtext']}")
        if choice.id == self._current:
            detail.append("  ·  current", style=f"not bold {SYMPHONY_COLORS['muted']}")
        return detail


class EffortPickerScreen(LevelPickerScreen):
    TITLE_TEXT = "Effort"
    ENDS = ("Faster", "Smarter")
    DEFAULT_NAME = "model default"
    BINDINGS = [Binding("ctrl+t", "cycle", "Next level", show=False)]

    def __init__(self, options: tuple[LevelOption, ...], current: str, model: str) -> None:
        default = next(option for option in options if option.id == DEFAULT_EFFORT)
        super().__init__(tuple(option for option in options if option is not default), default, current, model)

    def action_cycle(self) -> None:
        self._select(0 if self._selected is None else (self._selected + 1) % len(self._levels))


class CompactionPickerScreen(LevelPickerScreen):
    TITLE_TEXT = "Auto-compact"
    ENDS = ("Sooner", "Later")

    def __init__(self, options: tuple[LevelOption, ...], current: str, model: str) -> None:
        default = next(option for option in options if option.id == DEFAULT_COMPACTION)
        super().__init__(options, default, current, model)
