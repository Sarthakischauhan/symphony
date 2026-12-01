"""Prompt editor and composer chrome."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Optional, Protocol

from textual import events
from textual.containers import Container, Horizontal
from textual.message import Message
from textual.widgets import Button, Static, TextArea

from coding_agent.tui.screens.modal import ContentModal
from coding_agent.tui.tools.images import ImageAttachment, ImageModal, dropped_image_paths
from coding_agent.tui.transcript import UserMessage

if TYPE_CHECKING:
    from core_ai.types import Content

    from coding_agent.tui.composer.slash_menu import SlashMenu


@dataclass(frozen=True)
class QueuedTurn:
    """Composer submission: model content, visible text, pastes, and images."""

    content: Content
    text: str
    pasted_chunks: tuple[str, ...]
    images: tuple[ImageAttachment, ...]
    voice: bool = False


class PromptMenus(Protocol):
    """The slash and question menus a prompt drives, owned by the main app.

    A prompt with no menus (the subagent screen) only edits and submits.
    """

    @property
    def question_pending(self) -> bool: ...

    def slash_menu(self) -> SlashMenu: ...

    def approval_menu(self) -> SlashMenu: ...

    def choose_menu_option(self, menu: SlashMenu, *, submit: bool) -> None: ...

    async def answer_question(self, answer: str) -> None: ...


class PromptInput(TextArea):
    """Multiline prompt editor with compact handling for large pastes and images."""

    class Submitted(Message):
        def __init__(self, text_area: "PromptInput") -> None:
            self.input = text_area
            super().__init__()

    class CommitVoice(Message):
        """Enter while voice mode listens: commit the utterance, do not submit."""

    COMPACT_PASTE_AFTER = UserMessage.COMPACT_PASTE_AFTER

    def __init__(self, *args: Any, menus: Optional[PromptMenus],
                 voice_active: Callable[[], bool], **kwargs: Any) -> None:
        self.menus = menus
        self._voice_active = voice_active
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

    def on_key(self, event: events.Key) -> None:
        """Submit on Enter; preserve Shift+Enter for inserting a newline."""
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
        # Voice mode is listening. Enter commits the utterance; it must not
        # submit the partial transcript as a typed turn.
        if self._voice_active():
            self.post_message(self.CommitVoice())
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
        """Restore compact markers to the clipboard text sent to the agent."""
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


PROMPT_PLACEHOLDER = "Ask Symphony..."


class QueuedPrompt(Container):
    """Follow-up prompt controls shown on one line inside the composer."""

    def compose(self):  # type: ignore[no-untyped-def]
        yield Static("", id="queued-prompt-text", markup=False)
        yield Button("Send now", id="queued-send-now", variant="default")
        yield Button("Edit", id="queued-edit", variant="default")

    def refresh_queue(self, queued: Sequence[QueuedTurn]) -> None:
        visible = bool(queued)
        if self.display != visible:
            self.display = visible
        if queued:
            count = f" ({len(queued)})" if len(queued) > 1 else ""
            preview = " ".join(queued[0].text.splitlines())
            self.query_one("#queued-prompt-text", Static).update(f"Queued{count}: {preview}")


class Composer(Container):
    """Borderless prompt under a thin separator, for composing messages.

    ``menus`` is the app on the main screen; ``None`` where there are no
    slash or question menus (the subagent screen).
    """

    def __init__(self, *, menus: Optional[PromptMenus], voice_active: Callable[[], bool],
                 **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._menus = menus
        self._voice_active = voice_active

    def compose(self):  # type: ignore[no-untyped-def]
        with Horizontal(id="composer-row"):
            yield PromptInput(
                placeholder=PROMPT_PLACEHOLDER,
                id="prompt",
                soft_wrap=True,
                show_line_numbers=False,
                menus=self._menus,
                voice_active=self._voice_active,
            )
