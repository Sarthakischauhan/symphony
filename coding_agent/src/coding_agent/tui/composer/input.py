from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, Optional, Protocol

from textual import events
from textual.containers import Container, Horizontal
from textual.message import Message
from textual.widgets import Button, Static, TextArea

from coding_agent.tui.base import ContentModal
from coding_agent.tui.images import ImageAttachment, ImageModal, display_from_content, dropped_image_paths
from coding_agent.tui.transcript import UserMessage

if TYPE_CHECKING:
    from core_ai.types import Content

    from coding_agent.tui.composer.menu import SlashMenu
    from core_harness import InboxItem

PROMPT_PLACEHOLDER = "Ask Symphony..."
VISIBLE_QUEUED = 4


@dataclass(frozen=True)
class QueuedTurn:
    content: Content
    text: str
    pasted_chunks: tuple[str, ...]
    images: tuple[ImageAttachment, ...]

    def inbox_payload(self) -> dict[str, Any]:
        spans = []
        for chunk in self.pasted_chunks:
            start = self.text.find(chunk)
            if start >= 0:
                spans.append([start, start + len(chunk)])
        return {"text": self.text, "pasted": spans, "images": [
            image.marker for image in self.images if image.marker in self.text
        ]}

    @classmethod
    def from_inbox(cls, content: Content, payload: Mapping[str, Any]) -> QueuedTurn:
        shown, images = display_from_content(content)
        text = str(payload.get("text") or shown)
        markers = payload.get("images") or [image.marker for image in images]
        return cls(
            content, text,
            tuple(text[start:end] for start, end in payload.get("pasted") or ()),
            tuple(replace(image, marker=marker) for image, marker in zip(images, markers)),
        )


class PromptMenus(Protocol):
    @property
    def question_pending(self) -> bool: ...

    @property
    def question_form_active(self) -> bool: ...

    def slash_menu(self) -> SlashMenu: ...

    def approval_menu(self) -> SlashMenu: ...

    def choose_menu_option(self, menu: SlashMenu, *, submit: bool) -> None: ...

    def navigate_question(self, offset: int) -> None: ...

    def confirm_question(self, text: str | None = None) -> None: ...

    async def answer_question(self, answer: str) -> None: ...

    def edit_last_queued(self) -> bool: ...


class PromptInput(TextArea):
    class Submitted(Message):
        def __init__(self, text_area: PromptInput, *, steer: bool = False) -> None:
            self.input = text_area
            self.steer = steer
            super().__init__()

    COMPACT_PASTE_AFTER = UserMessage.COMPACT_PASTE_AFTER

    def __init__(self, *args: Any, menus: Optional[PromptMenus], **kwargs: Any) -> None:
        self.menus = menus
        self._pasted_chunks: list[tuple[str, str]] = []
        self._images: list[ImageAttachment] = []
        self._image_seq = 0
        self.submit_on_enter = True
        super().__init__(*args, **kwargs)

    @property
    def value(self) -> str:
        return self.text

    @value.setter
    def value(self, value: str) -> None:
        self.load_text(value)

    @property
    def cursor_position(self) -> int:
        return self.document.get_index_from_location(self.cursor_location)

    @cursor_position.setter
    def cursor_position(self, value: int) -> None:
        self.cursor_location = self.document.get_location_from_index(value)

    def action_submit(self) -> None:
        self.post_message(self.Submitted(self))

    def action_steer(self) -> None:
        self.post_message(self.Submitted(self, steer=True))

    def on_key(self, event: events.Key) -> None:
        if event.key == "shift+enter":
            self.insert("\n")
            event.prevent_default()
            event.stop()
            return
        menus = self.menus
        if menus is None:
            if event.key == "enter" and self.submit_on_enter:
                self.action_submit()
                event.prevent_default()
                event.stop()
            return
        menu = menus.slash_menu()
        pending = menus.question_pending
        if pending and menu.display and menu._multi_select and event.key == "space" and not self.value:
            choice = menu.selected_value
            if choice in menu._selected_questions:
                menu._selected_questions.remove(choice)
            elif choice:
                menu._selected_questions.add(choice)
            menu._render_options()
            event.prevent_default()
            event.stop()
            return
        if pending and menus.question_form_active:
            if event.key == "enter":
                menus.confirm_question()
                event.prevent_default()
                event.stop()
                return
            if event.key in {"tab", "backtab", "shift+tab"}:
                menus.navigate_question(-1 if event.key in {"backtab", "shift+tab"} else 1)
                event.prevent_default()
                event.stop()
                return
            if event.key in {"left", "right"} and not self.value:
                menus.navigate_question(-1 if event.key == "left" else 1)
                event.prevent_default()
                event.stop()
                return
        if event.key == "up" and not (
            self.text or pending or menu.display or menus.approval_menu().display
        ) and menus.edit_last_queued():
            event.prevent_default()
            event.stop()
            return
        if event.key != "enter":
            return
        if pending and menu.display and self.value.strip():
            self.action_submit()
            event.prevent_default()
            event.stop()
            return
        if pending and menu.display and menu._multi_select:
            import json

            answer = json.dumps([choice for choice in menu._questions if choice in menu._selected_questions], ensure_ascii=False) if menu._selected_questions else ""
            if answer:
                self.call_later(menus.answer_question, answer)
            event.prevent_default()
            event.stop()
            return
        approval_menu = menus.approval_menu()
        if approval_menu.display and approval_menu.selected_value:
            menus.choose_menu_option(approval_menu, submit=True)
        elif menu.display and menu.selected_value:
            menus.choose_menu_option(menu, submit=True)
        elif self.submit_on_enter:
            self.action_submit()
        else:
            return
        event.prevent_default()
        event.stop()

    @property
    def pasted_chunks(self) -> tuple[str, ...]:
        return tuple(content for _marker, content in self._pasted_chunks)

    @property
    def images(self) -> tuple[ImageAttachment, ...]:
        return tuple(self._images)

    def expanded_value(self, value: str | None = None) -> str:
        expanded = self.value if value is None else value
        for marker, content in self._pasted_chunks:
            expanded = expanded.replace(marker, content, 1)
        return expanded

    def take_pasted_chunks(self) -> tuple[str, ...]:
        chunks = self.pasted_chunks
        self._pasted_chunks.clear()
        return chunks

    def take_images(self) -> tuple[ImageAttachment, ...]:
        images = self.images
        self._images.clear()
        self._image_seq = 0
        return images

    def restore_turn(self, turn: QueuedTurn) -> None:
        text = turn.text
        self._pasted_chunks = []
        for chunk in turn.pasted_chunks:
            if chunk in text:
                marker = f"[{len(chunk):,} chars]"
                text = text.replace(chunk, marker, 1)
                self._pasted_chunks.append((marker, chunk))
        self._images = list(turn.images)
        self._image_seq = max((int(image.number) for image in turn.images), default=0)
        self.load_text(text)
        self.cursor_position = len(text)

    def _insert_paste(self, content: str) -> None:
        if not content:
            return
        paths = dropped_image_paths(content)
        if paths:
            for path in paths:
                self._attach_image(path)
            return
        start, end = self.selection.start, self.selection.end
        should_compact = (
            len(content) > self.COMPACT_PASTE_AFTER or "\n" in content or "\r" in content
        )
        if not should_compact:
            self.replace(content, start, end)
            return
        marker = f"[{len(content):,} chars]"
        self.replace(marker, start, end)
        self._pasted_chunks.append((marker, content))

    def _attach_image(self, path: Path) -> None:
        self._image_seq += 1
        marker = f"[Image {self._image_seq}]"
        self._images.append(ImageAttachment.from_path(path, marker))
        start, end = self.selection.start, self.selection.end
        index = self.document.get_index_from_location(start)
        prefix = ""
        if index > 0 and self.value[index - 1] not in " \n\t":
            prefix = " "
        self.replace(f"{prefix}{marker} ", start, end)

    def _on_paste(self, event: Any) -> None:
        self._insert_paste(str(event.text))
        event.prevent_default()
        event.stop()

    def action_paste(self) -> None:
        self._insert_paste(self.app.clipboard)

    def on_click(self, event: Any) -> None:
        position = self.cursor_position
        search_from = 0
        for marker, content in self._pasted_chunks:
            start = self.value.find(marker, search_from)
            if start < 0:
                continue
            end = start + len(marker)
            if start <= position <= end:
                self.app.push_screen(ContentModal(content))
                event.stop()
                return
            search_from = end
        search_from = 0
        for image in self._images:
            start = self.value.find(image.marker, search_from)
            if start < 0:
                continue
            end = start + len(image.marker)
            if start <= position <= end:
                self.app.push_screen(ImageModal(image))
                event.stop()
                return
            search_from = end


class QueuedPrompt(Container):
    def compose(self):  # type: ignore[no-untyped-def]
        yield Static("", id="queued-prompt-text", markup=False)
        yield Button("Send now ↵", id="queued-send-now", variant="default")
        yield Button("Edit last ↑", id="queued-edit", variant="default")

    def refresh_queue(self, items: Sequence[InboxItem], *, busy: bool) -> None:
        visible = bool(items)
        if self.display != visible:
            self.display = visible
        if visible:
            self.query_one("#queued-send-now", Button).display = not busy or any(
                item.delivery == "queue" for item in items
            )
            self.query_one("#queued-prompt-text", Static).update("\n".join(_queue_lines(items)))


def _queue_lines(items: Sequence[InboxItem]) -> list[str]:
    queued = [item for item in items if item.delivery == "queue"]
    lines = [f"Steering: {_preview(item)}" for item in items if item.delivery == "steer"]
    count = f" ({len(queued)})" if len(queued) > 1 else ""
    lines.extend(
        f"Queued{count}: {_preview(item)}" if position == 1 else f"  {position}. {_preview(item)}"
        for position, item in enumerate(queued[:VISIBLE_QUEUED], start=1)
    )
    if len(queued) > VISIBLE_QUEUED:
        lines.append(f"  +{len(queued) - VISIBLE_QUEUED} more")
    return lines


def _preview(item: InboxItem) -> str:
    return " ".join(QueuedTurn.from_inbox(item.content, item.payload).text.split())


class Composer(Container):
    def __init__(self, *, menus: Optional[PromptMenus], **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._menus = menus

    def compose(self):  # type: ignore[no-untyped-def]
        with Horizontal(id="composer-row"):
            yield PromptInput(
                placeholder=PROMPT_PLACEHOLDER,
                id="prompt",
                soft_wrap=True,
                show_line_numbers=False,
                menus=self._menus,
            )
