from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional, Sequence, Union

from rich.console import RenderableType
from rich.text import Text
from textual import events
from textual.app import ComposeResult
from textual.containers import Container, VerticalScroll
from textual.geometry import Offset
from textual.widget import AwaitMount, Widget
from textual.widgets import Static

from coding_agent.tui.base import ModalBase, ModalCloseButton, ModalScroll
from coding_agent.tui.theme import SYMPHONY_COLORS
from coding_agent.tui.transcript.messages import (
    USER_PROMPT_GLYPH,
    USER_PROMPT_GUTTER,
    ArtifactRow,
    RunSummary,
)
from coding_agent.tui.welcome import Welcome

PAGE_ROWS = 20


@dataclass(frozen=True, eq=False)
class LazyRow:
    kind: Callable[..., Widget]
    args: tuple[Any, ...] = ()
    options: Mapping[str, Any] = field(default_factory=dict)

    def build(self) -> Widget:
        return self.kind(*self.args, **self.options)


Row = Union[Widget, LazyRow]


class EarlierRows(Static):
    def show_count(self, count: int) -> None:
        noun = "row" if count == 1 else "rows"
        self.update(Text(f"  ↑ {count:,} earlier {noun} · scroll up or click to show", style=SYMPHONY_COLORS["muted"]))

    def on_click(self, event: events.Click) -> None:
        event.stop()
        if isinstance(self.parent, TranscriptScroll):
            self.parent.show_earlier()


class TranscriptSkeleton(Static):
    SHAPE = ((True, 0.4), None, (False, 0.9), (False, 0.75), (False, 0.5), None, (True, 0.3), None, (False, 0.85), (False, 0.6))

    def render(self) -> RenderableType:
        width = max(self.content_size.width - USER_PROMPT_GUTTER, 8)
        text = Text()
        for index, line in enumerate(self.SHAPE):
            if index:
                text.append("\n")
            if line is not None:
                prompt, share = line
                text.append((USER_PROMPT_GLYPH if prompt else "").ljust(USER_PROMPT_GUTTER), style=SYMPHONY_COLORS["muted_dim"])
                text.append("━" * max(4, int(width * share)), style=SYMPHONY_COLORS["edge"])
        return text


class TranscriptScroll(VerticalScroll):
    def __init__(self, *, id: Optional[str] = None, placeholder: Optional[Widget] = None) -> None:
        super().__init__(id=id)
        self.placeholder = placeholder
        self.earlier: list[Row] = []
        self._header: Optional[EarlierRows] = None
        self._showing = False

    def compose(self) -> ComposeResult:
        if self.placeholder is not None:
            yield self.placeholder

    def on_mount(self) -> None:
        self.anchor()

    def following_tail(self) -> bool:
        return self._anchored and not self._anchor_released

    def dismiss_placeholder(self) -> None:
        if self.placeholder is not None:
            self.placeholder.remove()
            self.placeholder = None

    def show_placeholder(self, placeholder: Widget) -> None:
        self.dismiss_placeholder()
        self.placeholder = placeholder
        self.mount(placeholder)

    def add_row(self, row: Widget) -> None:
        self.dismiss_placeholder()
        self.mount(row)

    def prepend_rows(self, rows: Sequence[Row]) -> Optional[AwaitMount]:
        self.dismiss_placeholder()
        self.earlier[:0] = rows
        shown = sum(1 for child in self.children if not isinstance(child, (EarlierRows, Welcome, TranscriptSkeleton)))
        return self.show_earlier(PAGE_ROWS - shown, keep_place=False)

    async def restore(self, rows: Sequence[Row]) -> None:
        placeholder, self.placeholder = self.placeholder, None
        with self.app.batch_update():
            if (mounting := self.prepend_rows(rows)) is not None:
                await mounting
            if placeholder is not None:
                await placeholder.remove()

    def show_earlier(self, count: int = PAGE_ROWS, *, keep_place: bool = True) -> Optional[AwaitMount]:
        waiting = self.earlier[max(0, len(self.earlier) - count) :] if count > 0 else []
        rows = [row.build() if isinstance(row, LazyRow) else row for row in waiting]
        mounting: Optional[AwaitMount] = None
        if rows:
            del self.earlier[-len(rows) :]
            top = next((child for child in self.children if not isinstance(child, (EarlierRows, Welcome, TranscriptSkeleton))), None)
            before_y = top.virtual_region.y if top is not None else 0
            if self._header is not None:
                mounting = self.mount(*rows, after=self._header)
            else:
                mounting = self.mount(*rows, before=0 if self.children else None)
            if keep_place and top is not None and not self.following_tail():
                self._showing = True
                self.call_after_refresh(self._keep_place, top, before_y)
        if self.earlier and self._header is None:
            self._header = EarlierRows(classes="earlier-rows")
            self.mount(self._header, before=0 if self.children else None)
        if self._header is not None:
            if self.earlier:
                self._header.show_count(len(self.earlier))
            else:
                self._header.remove()
                self._header = None
        return mounting

    def _keep_place(self, top: Widget, before_y: int) -> None:
        self._showing = False
        delta = top.virtual_region.y - before_y
        if delta:
            self.scroll_to(y=self.scroll_y + delta, animate=False, immediate=True)

    def reveal(self, row: Widget) -> bool:
        if row not in self.earlier:
            return False
        self.show_earlier(len(self.earlier) - self.earlier.index(row))
        return True

    def watch_scroll_y(self, old_value: float, new_value: float) -> None:
        super().watch_scroll_y(old_value, new_value)
        if self.earlier and not self._showing and new_value < old_value and new_value < self.size.height:
            self._showing = True
            self.call_after_refresh(self._show_on_scroll)

    def _show_on_scroll(self) -> None:
        self._showing = False
        self.show_earlier()

    def remove_recaps(self) -> None:
        self.earlier[:] = [
            row for row in self.earlier
            if not (
                isinstance(row, LazyRow) and row.kind is RunSummary and row.options.get("event_type") == "turn_recap"
                or isinstance(row, RunSummary) and row.has_class("turn-recap")
            )
        ]
        for recap in self.query("RunSummary.turn-recap"):
            recap.remove()
        if self._header is not None:
            if self.earlier:
                self._header.show_count(len(self.earlier))
            else:
                self._header.remove()
                self._header = None

    def clear_rows(self) -> None:
        self.placeholder = None
        self.earlier.clear()
        self._header = None
        self.remove_children()

    def _wheel_leaves_tail(self, event: events.MouseScrollUp | events.MouseScrollDown) -> bool:
        if event.ctrl or event.shift:
            return False
        self.app.animator.force_stop_animation(self, "scroll_y")
        self.app.animator.force_stop_animation(self, "scroll_x")
        if self.is_anchored:
            self.release_anchor()
        return True

    def _on_mouse_scroll_down(self, event: events.MouseScrollDown) -> None:
        self._wheel_leaves_tail(event)

    def _on_mouse_scroll_up(self, event: events.MouseScrollUp) -> None:
        self._wheel_leaves_tail(event)

    def anchor(self, anchor: bool = True) -> None:
        if anchor and self._anchored and self._anchor_released:
            return
        self._anchored = anchor
        if anchor:
            self.scroll_end(animate=True, duration=0.35, easing="out_cubic")

    @property
    def scroll_offset(self) -> Offset:
        offset = super().scroll_offset
        return Offset(offset.x, max(0, offset.y))


class ArtifactsScreen(ModalBase[None]):
    CSS = """
    ArtifactsScreen { align: center middle; background: rgba(0, 0, 0, 0.52); }
    #artifacts-pane {
        width: 80; max-width: 90%; height: auto; max-height: 80%;
        padding: 0 1 1 1; background: $palette-background; border: round $palette-edge;
    }
    #artifacts-title { height: 3; padding: 1 1 0 1; text-style: bold; color: $palette-foreground; }
    #artifacts-list { height: auto; max-height: 20; }
    #artifacts-list .artifact { height: auto; padding: 0 1 1 1; }
    """

    def __init__(self, artifacts: list[tuple[str, str, Path]]) -> None:
        super().__init__()
        self.artifacts = artifacts

    def compose(self) -> ComposeResult:
        with Container(id="artifacts-pane"):
            yield ModalCloseButton("esc", id="modal-close")
            yield Static("Artifacts", id="artifacts-title")
            with ModalScroll(id="artifacts-list"):
                for title, detail, path in self.artifacts:
                    yield ArtifactRow(title, detail, path)
