
from __future__ import annotations

from typing import Generic, TypeVar

from rich.console import Group
from rich.text import Text
from textual import events
from textual.app import ScreenStackError
from textual.binding import Binding
from textual.containers import Container, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Static

from coding_agent.tui.theme import CONTENT_MODAL_CSS, SYMPHONY_COLORS

ResultT = TypeVar("ResultT")


class ModalCloseButton(Static, can_focus=True):

    def on_click(self, event: events.Click) -> None:
        event.stop()
        dismiss_overlay(self.screen)

    def on_key(self, event: events.Key) -> None:
        if event.key in {"enter", "space"}:
            event.stop()
            dismiss_overlay(self.screen)


class ModalScroll(VerticalScroll):

    BINDINGS = [
        Binding("escape", "close_modal", "Close", show=False, priority=True),
    ]

    def action_close_modal(self) -> None:
        dismiss_overlay(self.screen)

    async def _on_key(self, event: events.Key) -> None:
        if event.key == "escape":
            event.stop()
            dismiss_overlay(self.screen)
            return
        await super()._on_key(event)


class ModalBase(ModalScreen[ResultT], Generic[ResultT]):

    BINDINGS = [
        Binding("escape", "close_modal", "Close", show=False, priority=True),
    ]

    def action_close_modal(self) -> None:
        dismiss_overlay(self)


def dismiss_overlay(screen: ModalScreen[object], result: object = None) -> bool:
    app = screen.app
    if not screen.is_current or len(app.screen_stack) <= 1:
        return False
    try:
        screen.dismiss(result)
    except ScreenStackError:
        return False
    return True


def _numbered_text(content: str) -> Text:
    lines = content.splitlines()
    if not lines:
        lines = [""]
    width = max(2, len(str(len(lines))))
    rendered = Text(no_wrap=True, overflow="crop")
    for number, line in enumerate(lines, start=1):
        rendered.append(f"{number:>{width}} │ ", style=SYMPHONY_COLORS["muted"])
        rendered.append(line, style=SYMPHONY_COLORS["foreground"])
        if number != len(lines):
            rendered.append("\n")
    return rendered


class ContentModal(ModalBase[None]):

    CSS = CONTENT_MODAL_CSS

    def __init__(self, content: str) -> None:
        super().__init__()
        self.content = content

    def compose(self):  # type: ignore[no-untyped-def]
        with Container(id="content-pane", classes="modal-pane"):
            yield ModalCloseButton("Esc", id="modal-close")
            yield Static("Text preview", id="content-title")
            with ModalScroll(id="content-body", classes="modal-body"):
                yield Static(self.content, id="content-text", markup=False)
                yield Static(_numbered_text(self.content), id="content-numbered", markup=False)
            yield Static("↑↓ scroll   ·   Esc close", classes="modal-footer")


def loading_skeleton(label: str) -> Text:
    text = Text(label, style=SYMPHONY_COLORS["muted"])
    text.append("\n\n" + "━" * 28 + "\n" + "━" * 20 + "\n\n" + "━" * 24, style=SYMPHONY_COLORS["edge"])
    return text


class EmptyState(Static):

    def __init__(self, title: str, detail: str, **kwargs: object) -> None:
        super().__init__(
            Group(
                Text("◇", style="bold " + SYMPHONY_COLORS["muted"]),
                Text(title, style="bold " + SYMPHONY_COLORS["foreground"]),
                Text(detail, style=SYMPHONY_COLORS["muted_dim"]),
            ),
            classes="empty-state",
            **kwargs,
        )
