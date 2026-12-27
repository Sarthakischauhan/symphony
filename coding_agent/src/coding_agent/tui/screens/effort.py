from __future__ import annotations

from rich.text import Text
from textual import events
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Vertical
from textual.message import Message
from textual.widgets import Static

from coding_agent.commands.catalog import DEFAULT_EFFORT, EffortOption
from coding_agent.tui.base import ModalBase
from coding_agent.tui.theme import SYMPHONY_COLORS

MAX_CELL = 12
MIN_CELL = 4
HINT = "←/→ adjust  ·  d model default  ·  Enter apply  ·  Esc cancel"
SHORT_HINT = "←/→  ·  d default  ·  Enter  ·  Esc"
SHORT_NAMES = {"minimal": "min", "medium": "med", "xhigh": "xhi"}


class EffortSlider(Static):
    class Picked(Message):
        def __init__(self, index: int) -> None:
            self.index = index
            super().__init__()

    def __init__(self, levels: tuple[EffortOption, ...], selected: int | None) -> None:
        self.levels = levels
        self.selected = selected
        super().__init__(id="effort-slider")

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
        ends = Text("Faster", style=colors["muted"])
        ends.append("Smarter".rjust(span - len("Faster")))
        rail, names = Text(), Text()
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
            name = level.id if len(level.id) < cell else SHORT_NAMES.get(level.id, level.id)
            names.append(name[: cell - 1].center(cell - 1) + " ", style=chosen)
        return Text("\n", no_wrap=True).join([ends, rail, names])

    def on_click(self, event: events.Click) -> None:
        index = event.x // self.cell(self.content_size.width)
        if 0 <= index < len(self.levels):
            event.stop()
            self.post_message(self.Picked(index))


class EffortPickerScreen(ModalBase[str | None]):
    BINDINGS = [
        Binding("left,h", "step(-1)", "Faster", show=False),
        Binding("right,l", "step(1)", "Smarter", show=False),
        Binding("ctrl+t", "cycle", "Next level", show=False),
        Binding("d", "use_default", "Model default", show=False),
        Binding("enter", "apply", "Apply", show=False),
        *[Binding(str(number), f"pick({number - 1})", show=False) for number in range(1, 10)],
    ]

    def __init__(self, options: tuple[EffortOption, ...], current: str, model: str) -> None:
        super().__init__()
        self._default = next(option for option in options if option.id == DEFAULT_EFFORT)
        self._levels = tuple(option for option in options if option.id != DEFAULT_EFFORT)
        self._current = current
        self._model = model
        self._selected = next((index for index, level in enumerate(self._levels) if level.id == current), None)

    @property
    def choice(self) -> EffortOption:
        return self._default if self._selected is None else self._levels[self._selected]

    def compose(self) -> ComposeResult:
        with Vertical(id="effort-pane"):
            yield Static(self._title(), id="effort-title", markup=False)
            yield EffortSlider(self._levels, self._selected)
            yield Static(self._detail(), id="effort-detail", markup=False)
            yield Static(HINT, id="effort-hint", markup=False)

    def on_resize(self, event: events.Resize) -> None:
        self.query_one("#effort-hint", Static).update(HINT if event.size.width >= 74 else SHORT_HINT)

    def on_effort_slider_picked(self, event: EffortSlider.Picked) -> None:
        self.action_pick(event.index)

    def action_step(self, offset: int) -> None:
        if self._selected is None:
            self._select((len(self._levels) - 1) // 2)
            return
        self._select(min(max(self._selected + offset, 0), len(self._levels) - 1))

    def action_cycle(self) -> None:
        self._select(0 if self._selected is None else (self._selected + 1) % len(self._levels))

    def action_pick(self, index: int) -> None:
        if index < len(self._levels):
            self._select(index)

    def action_use_default(self) -> None:
        self._select(None)

    def action_apply(self) -> None:
        self.dismiss(None if self.choice.id == self._current else self.choice.id)

    def _select(self, selected: int | None) -> None:
        self._selected = selected
        self.query_one(EffortSlider).show(selected)
        self.query_one("#effort-detail", Static).update(self._detail())

    def _title(self) -> Text:
        title = Text("Effort", style=f"bold {SYMPHONY_COLORS['foreground']}", no_wrap=True, overflow="ellipsis")
        title.append(f"  {self._model}", style=f"not bold {SYMPHONY_COLORS['muted']}")
        return title

    def _detail(self) -> Text:
        choice = self.choice
        detail = Text(choice.label, style=f"bold {SYMPHONY_COLORS['accent']}")
        detail.append(f"  {choice.description}", style=f"not bold {SYMPHONY_COLORS['subtext']}")
        if choice.id == self._current:
            detail.append("  ·  current", style=f"not bold {SYMPHONY_COLORS['muted']}")
        return detail
