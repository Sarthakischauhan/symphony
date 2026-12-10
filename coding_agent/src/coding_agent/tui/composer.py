"""The composer: the prompt editor with pastes and images, the slash and approval menus, and the app mixin that turns submissions into turns."""
from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any, Mapping, Optional, Protocol

from rich.text import Text
from textual import events
from textual.containers import Container, Horizontal
from textual.message import Message
from textual.widgets import Button, OptionList, Static, TextArea
from textual.widgets.option_list import Option
from textual.worker import WorkerState, get_current_worker

from coding_agent.commands.catalog import (
    EffortOption,
    ModelOption,
    PersonalityOption,
    SlashCommand,
    command_matches,
    effort_matches,
    effort_options_for_model,
    model_matches,
    model_supports_effort,
    personality_matches,
)
from coding_agent.config.credentials import OFFLINE_HINT
from coding_agent.extensions.roots import BUNDLED_SKILLS
from coding_agent.tui.base import ContentModal
from coding_agent.tui.chrome import DEFAULT_HINT, ComposerOverlay
from coding_agent.tui.images import ImageAttachment, ImageModal, build_user_content, dropped_image_paths
from coding_agent.tui.panels import FileOption, active_file_mention, complete_file_mention
from coding_agent.tui.theme import SYMPHONY_COLORS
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


APPROVAL_TOOLS: dict[str, tuple[str, str, str]] = {
    # tool name: (border label, title, prefix for the subject line)
    "bash": ("Bash", "Run this command?", "$ "),
    "web_search": ("Web Search", "Search the web?", ""),
    "write_file": ("Write", "", ""),
    "generate_image": ("Image", "", ""),
    "patch": ("Update", "", ""),
}


APPROVAL_CHOICES: dict[str, tuple[str, str]] = {
    # choice: (colour, what it means)
    "Allow once": ("#8fc49a", "just this call"),
    "Always allow": ("#e0b66b", "stop asking for anything this session"),
    "Deny": ("#df8b91", "skip it; the agent is told no"),
}


_SUBJECT = re.compile(r"`([^`]*)`")


class SlashMenu(OptionList):
    """Cached completion menu for files and commands."""

    _files_cache: tuple[FileOption, ...] | None = None
    _matches_cache: dict[tuple[str, str], tuple[Option, ...]] = {}

    """Discoverable command suggestions displayed above the composer."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, markup=False, **kwargs)
        self.selected_index = 0
        self._option_offset = 0
        self._commands: tuple[SlashCommand, ...] = ()
        self._models: tuple[ModelOption, ...] = ()
        self._personalities: tuple[PersonalityOption, ...] = ()
        self._efforts: tuple[EffortOption, ...] = ()
        self._files: tuple[FileOption, ...] = ()
        self._questions: tuple[str, ...] = ()
        self._question_text = ""
        self._question_kind = ""
        self._question_tool = ""
        self._question_descriptions: dict[str, str] = {}
        self._multi_select = False
        self._selected_questions: set[str] = set()
        self._current_model = ""
        self._current_personality = ""
        self._current_effort = ""

    @property
    def selected_value(self) -> str:
        if self._files:
            return f"@{self._files[self.selected_index].path}"
        if self._models:
            return f"/model {self._models[self.selected_index].id}"
        if self._personalities:
            return f"/personality {self._personalities[self.selected_index].id}"
        if self._efforts:
            return f"/effort {self._efforts[self.selected_index].id}"
        if self._questions:
            return self._questions[self.selected_index]
        if self._commands:
            return f"/{self._commands[self.selected_index].name}"
        return ""

    @property
    def is_file_selector(self) -> bool:
        return bool(self._files)

    @property
    def _choice_count(self) -> int:
        return (
            len(self._files)
            or len(self._models)
            or len(self._personalities)
            or len(self._efforts)
            or len(self._questions)
            or len(self._commands)
        )

    def move_selection(self, offset: int) -> None:
        count = self._choice_count
        if not count:
            return
        self.selected_index = (self.selected_index + offset) % count
        self.highlighted = self.selected_index + self._option_offset

    def _move_pointer_selection(self, offset: int) -> None:
        """Move selection without wrapping at the ends for pointer scrolling."""
        selected_index = min(
            max(0, self.selected_index + offset), self._choice_count - 1
        )
        if selected_index != self.selected_index:
            self.selected_index = selected_index
            self.highlighted = selected_index + self._option_offset

    def select_option_index(self, option_index: int) -> bool:
        """Synchronize selection from an OptionList pointer event."""
        selected_index = option_index - self._option_offset
        if not 0 <= selected_index < self._choice_count:
            return False
        self.selected_index = selected_index
        self.highlighted = option_index
        return True

    def on_option_list_option_highlighted(
        self, event: OptionList.OptionHighlighted
    ) -> None:
        """Keep pointer hover and keyboard selection on the same option."""
        selected_index = event.option_index - self._option_offset
        if 0 <= selected_index < self._choice_count:
            self.selected_index = selected_index

    def on_mouse_scroll_down(self, event: events.MouseScrollDown) -> None:
        if self._choice_count:
            self._move_pointer_selection(1)
            event.prevent_default()
            event.stop()

    def on_mouse_scroll_up(self, event: events.MouseScrollUp) -> None:
        if self._choice_count:
            self._move_pointer_selection(-1)
            event.prevent_default()
            event.stop()

    def _replace_choices(
        self,
        *,
        commands: tuple[SlashCommand, ...] = (),
        models: tuple[ModelOption, ...] = (),
        personalities: tuple[PersonalityOption, ...] = (),
        efforts: tuple[EffortOption, ...] = (),
        files: tuple[FileOption, ...] = (),
        questions: tuple[str, ...] = (),
        question_text: str = "",
        question_kind: str = "",
        selected_index: int = 0,
    ) -> None:
        self._commands = commands
        self._models = models
        self._personalities = personalities
        self._efforts = efforts
        self._files = files
        self._questions = questions
        self._question_text = question_text
        self._question_kind = question_kind
        self.selected_index = selected_index
        self.set_class(question_kind == "approval", "permission-menu")
        self.border_title = self.approval_label() if question_kind == "approval" else None
        self.set_class(bool(files), "file-menu")

        if self._choice_count or question_text:
            self._render_options()
        elif self.display:
            self._hide()

    def _hide(self) -> None:
        self._option_offset = 0
        self.clear_options()
        self.remove_class("permission-menu")
        self.remove_class("file-menu")
        self.border_title = None
        self._question_tool = ""
        self.display = False

    def set_commands(self, commands: tuple[SlashCommand, ...]) -> None:
        self._replace_choices(commands=commands)

    def set_models(self, models: tuple[ModelOption, ...], current: str = "") -> None:
        self._current_model = current
        self._replace_choices(models=models)

    def set_personalities(
        self, personalities: tuple[PersonalityOption, ...], current: str = ""
    ) -> None:
        self._current_personality = current
        self._replace_choices(personalities=personalities)

    def set_efforts(self, efforts: tuple[EffortOption, ...], current: str = "") -> None:
        self._current_effort = current
        selected_index = next(
            (index for index, effort in enumerate(efforts) if effort.id == current),
            0,
        )
        self._replace_choices(efforts=efforts, selected_index=selected_index)


    def set_files(self, files: tuple[FileOption, ...]) -> None:
        if self._files_cache == files:
            files = self._files_cache
        else:
            self._files_cache = files
        self._replace_choices(files=files)

    def set_question(
        self,
        question: str,
        choices: list[str],
        *,
        default: str = "",
        kind: str = "",
        descriptions: dict[str, str] | None = None,
        multi_select: bool = False,
        tool_name: str = "",
    ) -> None:
        self._question_tool = tool_name
        self._question_descriptions = descriptions or {}
        self._multi_select = multi_select
        self._selected_questions = set()
        selected_index = choices.index(default) if default in choices else 0
        self._replace_choices(
            questions=tuple(choices),
            question_text=question,
            question_kind=kind,
            selected_index=selected_index,
        )

    def _render_options(self) -> None:
        if self._question_text:
            rows, headers, hint = self._question_rows()
            self._set_rendered_options(rows, headers=headers, hint=hint)
            return

        rows = self._choice_rows()
        if self._files:
            self._set_rendered_options(
                rows,
                headers=[Text("  FILES", style="#666666")],
                hint="  ↑↓ select   Tab insert   Enter choose",
            )
            return
        self._set_rendered_options(
            rows, hint="   ↑/↓ select  ·  Enter choose  ·  Tab complete"
        )

    def _question_rows(self) -> tuple[list[Text], list[Text], str]:
        if self._question_kind == "approval":
            rows = [self._approval_choice(choice) for choice in self._questions]
            return rows, self._approval_headers(), " ↑↓ choose  ·  Enter confirm  ·  Esc deny"

        rows = []
        for index, choice in enumerate(self._questions, 1):
            mark = ("[x] " if choice in self._selected_questions else "[ ] ") if self._multi_select else ""
            row = Text(f"   {index}. {mark}{choice}", style="#c5c5c5")
            if self._question_descriptions.get(choice):
                row.append(f"  — {self._question_descriptions[choice]}", style="#858585")
            rows.append(row)
        headers = [Text(f"?  {self._question_text}", style="bold #d7d7d7")]
        hint = (
            "   ↑/↓ move  ·  Space toggle  ·  Enter submit  ·  type a custom answer"
            if self._multi_select else
            "   ↑/↓ select  ·  Enter choose  ·  type a custom answer"
            if self._questions else "   Type an answer  ·  Enter submit"
        )
        return rows, headers, hint

    @staticmethod
    def _approval_choice(choice: str) -> Text:
        """One choice: the label, then what choosing it does."""
        colour, meaning = APPROVAL_CHOICES.get(choice, ("#c5c5c5", ""))
        row = Text(" ")
        row.append(f"{choice:<14}", style=f"bold {colour}")
        if meaning:
            row.append(meaning, style="#6e6e6e")
        return row

    def _choice_rows(self) -> list[Text]:
        if self._files:
            return [self._file_row(file) for file in self._files]
        if self._models:
            return [self._model_row(model) for model in self._models]
        if self._personalities:
            return [
                self._described_row(
                    f"{'●' if item.id == self._current_personality else '○'} {item.id:<27}",
                    item.description,
                )
                for item in self._personalities
            ]
        if self._efforts:
            return [
                self._described_row(
                    f"{'●' if effort.id == self._current_effort else '○'} {effort.label:<27}",
                    effort.description,
                )
                for effort in self._efforts
            ]
        return [
            self._described_row(f"{command.usage:<22}", command.description)
            for command in self._commands
        ]

    def _model_row(self, model: ModelOption) -> Text:
        """Active model gets a mark. The rest stay plain so the list can scroll."""
        current = model.id == self._current_model
        name = model.label or model.id.split(":", 1)[-1]
        provider = model.id.split(":", 1)[0]
        row = Text("  ▸ " if current else "    ", style=f"bold {SYMPHONY_COLORS['accent']}")
        row.append(name, style="bold #ededed" if current else "#d0d0d0")
        row.append(f"   {provider}", style="#737373")
        if model.description and model.description != provider:
            detail = model.description.split("·", 1)[-1].strip()
            row.append(f"  {detail}", style="#5f5f5f")
        return row

    @staticmethod
    def _described_row(label: str, description: str) -> Text:
        row = Text(f"   {label}", style="bold #c5c5c5")
        row.append(description, style="#858585")
        return row

    @staticmethod
    def _file_row(file: FileOption) -> Text:
        path = PurePosixPath(file.path)
        parent = "" if str(path.parent) == "." else f"{path.parent}/"
        row = Text("  @  ", style="#7085ba")
        row.append(parent, style="#737373")
        row.append(path.name, style="#d0d0d0")
        occupied = 5 + len(parent) + len(path.name)
        row.append(" " * max(3, 58 - occupied))
        row.append(file.description, style="#5f5f5f")
        return row

    def _set_rendered_options(
        self,
        rows: list[Text],
        *,
        headers: list[Text] | None = None,
        hint: str,
    ) -> None:
        headers = headers or []
        self._option_offset = len(headers)
        options = [Option(header, disabled=True) for header in headers]
        options.extend(
            Option(row, id=f"choice-{index}") for index, row in enumerate(rows)
        )
        options.append(Option(Text(hint, style="#505050"), disabled=True))
        self.set_options(options)
        if rows:
            self.selected_index = min(self.selected_index, len(rows) - 1)
            self.highlighted = self.selected_index + self._option_offset
        self.display = True

    def _approval_headers(self) -> list[Text]:
        """A title that says what is being asked, then the exact subject.

        The harness asks "Allow bash command once?" with the command on the
        next line, or "Overwrite existing file `path`?" in one line. The title
        drops the quoted subject; the subject gets a line of its own.
        """
        summary, _, detail = self._question_text.partition("\n")
        # The TUI appends the size of a write: "… `a.py`? (1,234 bytes)".
        size = re.search(r"\s*\(([\d,]+ bytes)\)\s*$", summary)
        if size:
            summary = summary[: size.start()]
        _label, title, prefix = APPROVAL_TOOLS.get(self._question_tool, ("", "", ""))
        quoted = _SUBJECT.search(summary)
        subject = detail.strip().strip("`") or (quoted.group(1) if quoted else "")
        if not title:
            title = " ".join(_SUBJECT.sub("", summary).split()).replace(" to ?", "?").replace(" ?", "?")
            title = title or "Allow this?"
        heading = Text(f" {title}", style="bold #e8e8e8")
        if size:
            heading.append(f"  {size.group(1)}", style="#6e6e6e")
        headers = [heading]
        if subject:
            block = Text()
            for index, line in enumerate(subject.splitlines() or [subject]):
                if index:
                    block.append("\n")
                block.append(" ┃ ", style="#a77f3d")
                block.append(prefix if index == 0 else " " * len(prefix), style="#8a8a8a")
                block.append(line, style="#d8d8d8")
            headers.append(block)
        headers.append(Text(""))  # breathing room before the choices
        return headers

    def approval_label(self) -> str:
        """The tool named on the card's border, or "Permission" when unknown."""
        return APPROVAL_TOOLS.get(self._question_tool, ("Permission", "", ""))[0] or "Permission"


class ComposerSurface:
    """Composer submit, slash-menu navigation, and hint updates."""

    @property
    def question_pending(self) -> bool:
        """True while the agent waits for an answer in the composer menus."""
        return self._pending_question_id is not None

    def slash_menu(self) -> SlashMenu:
        """Slash commands, ``@`` files, and non-approval question choices."""
        return self.query_one("#slash-menu", SlashMenu)

    def approval_menu(self) -> SlashMenu:
        """Approval choices, shown directly above the composer."""
        return self.query_one("#approval-menu", SlashMenu)

    async def on_prompt_input_submitted(self, event: PromptInput.Submitted) -> None:
        text = event.input.expanded_value(event.input.text).strip()
        pasted_chunks = event.input.take_pasted_chunks()
        event.input.load_text("")
        if self._pending_question_id is not None:
            images = event.input.take_images()
            approval_menu = self.approval_menu()
            if approval_menu.display and approval_menu.selected_value:
                await self.answer_question(approval_menu.selected_value)
                if text:
                    user_content = build_user_content(text, images)
                    turn = QueuedTurn(user_content, text, pasted_chunks, images)
                    if self._busy:
                        self.queue_turn(turn)
                    else:
                        self._start_turn(turn)
                return
            await self.answer_question(self._submitted_question_answer(text))
            return
        if not text:
            event.input.take_images()
            return
        self.slash_menu().set_commands(())
        if text.startswith("/"):
            event.input.take_images()
            await self._run_slash_command(text)
            return
        images = event.input.take_images()
        if self._agent is None:
            self.add_notice(OFFLINE_HINT, "error")
            return
        user_content = build_user_content(text, images)
        if self._busy:
            # Do not disable the editor while the harness is working: a follow-up
            # can be prepared and submitted, then is dispatched FIFO afterward.
            self.queue_turn(QueuedTurn(user_content, text, pasted_chunks, images))
            return

        self._start_turn(QueuedTurn(user_content, text, pasted_chunks, images))

    def _start_turn(self, turn: QueuedTurn) -> None:
        self._run_generation += 1
        self._escape_confirm_until = 0.0
        self.sink.reset_cancel()
        self._assistant = None
        self._thinking = None
        self._reasoning = None
        self._process = None
        self._tools = {}
        self._tool_groups = {}
        self._open_tool_group = None
        self._mount_transcript(
            UserMessage(turn.text, pasted_chunks=turn.pasted_chunks, images=turn.images)
        )
        self.set_thinking("Thinking…")
        self._busy = True
        self._set_status("")
        # Let the submitted message paint before checkpoint and prompt setup.
        self.call_after_refresh(self.run_agent, turn.content)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id not in {"queued-send-now", "queued-edit"} or not self._queued_turns:
            return
        prompt = self.query_one("#prompt", PromptInput)
        if event.button.id == "queued-edit":
            if prompt.text:
                self.add_notice("Clear the composer before editing a queued message.")
                return
            prompt.load_text(self.pop_queued_turn().text)
            prompt.submit_on_enter = True
            prompt.disabled = False
            prompt.focus()
            return
        if not self._busy:
            self._start_turn(self.pop_queued_turn())
            return
        turn = self._queued_turns[0]
        from core_harness import UserInput

        if self.submit_op(UserInput(turn.content)):
            self.pop_queued_turn()
        else:
            self.add_notice("Message remains queued until the current run finishes.")

    def _composer_menu(self) -> SlashMenu:
        approval_menu = self.approval_menu()
        return approval_menu if approval_menu.display else self.slash_menu()

    def _show_file_matches(self, menu: SlashMenu, query: str) -> None:
        """Filter the last finished walk now; walk again in a worker if stale.

        The first ``@`` of a session has nothing to filter yet, so the menu
        fills when that walk lands (``_file_index_ready``).
        """
        cached = self._file_index.cached_matches(query)
        if cached is not None:
            menu.set_files(cached)
        if self._file_index.fresh:
            return
        walking = any(
            worker.group == "file-index"
            and worker.state in {WorkerState.PENDING, WorkerState.RUNNING}
            for worker in self.workers
        )
        if not walking:
            self.run_worker(
                self._walk_workspace, thread=True, group="file-index", exit_on_error=False
            )

    def _walk_workspace(self) -> None:
        """Worker thread: rebuild the ``@`` index, then refresh the menu."""
        self._file_index.rebuild()
        if not get_current_worker().is_cancelled:
            self.call_from_thread(self._file_index_ready)

    def _file_index_ready(self) -> None:
        if self._pending_question_id is not None:
            return
        prompt = self.query_one("#prompt", PromptInput)
        mention = active_file_mention(prompt.text)
        if mention is not None:
            _start, query = mention
            self._show_file_matches(self._composer_menu(), query)

    def on_text_area_changed(self, event: TextArea.Changed) -> None:
        # Only the app's own composer drives its menus; a pushed screen's
        # composer (the subagent screen) has none.
        if not isinstance(event.text_area, PromptInput) or event.text_area.menus is not self:
            return
        if self._pending_question_id is not None:
            return
        text = event.text_area.text
        if text and not text.startswith("/") and "@" not in text:
            return
        menu = self._composer_menu()
        mention = active_file_mention(event.text_area.text)
        if mention is not None:
            _start, query = mention
            self._show_file_matches(menu, query)
        elif event.text_area.text.startswith("/model "):
            current = self._agent.harness.model_id if self._agent is not None else ""
            menu.set_models(
                model_matches(
                    event.text_area.text.removeprefix("/model "),
                    self._model_options,
                ),
                current,
            )
        elif event.text_area.text.startswith("/personality "):
            current = self.config.personality or ""
            menu.set_personalities(
                personality_matches(event.text_area.text.removeprefix("/personality ")),
                current,
            )
        elif event.text_area.text.startswith("/effort "):
            current = "default"
            efforts = ()
            if self._agent is not None:
                current = self._agent.harness.reasoning_effort or "default"
                efforts = effort_options_for_model(self._agent.harness.model_id)
            menu.set_efforts(
                effort_matches(
                    event.text_area.text.removeprefix("/effort "),
                    efforts,
                ),
                current,
            )
        else:
            model_id = self._agent.harness.model_id if self._agent is not None else ""
            addon_commands = self._agent.user_addons.surface.slash_commands if self._agent is not None else ()
            menu.set_commands(
                command_matches(
                    event.text_area.text,
                    include_effort=model_supports_effort(model_id),
                    extra=addon_commands,
                )
            )

    def on_key(self, event: events.Key) -> None:
        """Navigate, choose, or complete the visible slash menu."""
        prompt = self.focused
        if not isinstance(prompt, PromptInput) or prompt.menus is not self:
            return
        if event.key in {"ctrl+enter", "control+enter"}:
            prompt.action_submit()
            event.prevent_default()
            event.stop()
            return
        menu = self._composer_menu()
        if not menu.display:
            return

        if event.key in {"up", "down"}:
            menu.move_selection(-1 if event.key == "up" else 1)
            event.prevent_default()
            event.stop()
            return
        if event.key in {"tab", "enter"} and menu.selected_value:
            self.choose_menu_option(menu, submit=event.key == "enter")
            event.prevent_default()
            event.stop()
        elif event.key == "enter" and self._pending_question_id is not None:
            self.call_later(prompt.action_submit)
            event.prevent_default()
            event.stop()

    def on_option_list_option_selected(
        self, event: OptionList.OptionSelected
    ) -> None:
        """Apply menu choices selected with the pointer."""
        if event.option_list.id not in {"slash-menu", "approval-menu"}:
            return
        menu = event.option_list
        assert isinstance(menu, SlashMenu)
        if menu.select_option_index(event.option_index):
            if self._pending_question_id is not None and menu._multi_select:
                choice = menu.selected_value
                if choice in menu._selected_questions:
                    menu._selected_questions.remove(choice)
                else:
                    menu._selected_questions.add(choice)
                menu._render_options()
                self.query_one("#prompt", PromptInput).focus()
            else:
                self.choose_menu_option(menu, submit=True)
        event.stop()

    def _submitted_question_answer(self, text: str) -> str:
        """Prefer the visible approval highlight over empty prompt text / default."""
        approval_menu = self.approval_menu()
        if approval_menu.display and approval_menu.selected_value:
            return approval_menu.selected_value
        return text or self._pending_question_default

    def choose_menu_option(self, menu: SlashMenu, *, submit: bool) -> None:
        """Apply the highlighted menu entry: answer a question, complete a file, or fill a command."""
        prompt = self.query_one("#prompt", PromptInput)
        if self._pending_question_id is not None and submit:
            answer = menu.selected_value
            menu.set_commands(())
            self.call_later(self.answer_question, answer)
            prompt.focus()
            return
        if menu.is_file_selector:
            prompt.value, cursor = complete_file_mention(
                prompt.value,
                menu.selected_value.removeprefix("@"),
            )
            prompt.cursor_position = cursor
            menu.set_commands(())
        else:
            prompt.value = menu.selected_value
            prompt.cursor_position = len(prompt.value)
            if submit:
                menu.set_commands(())
                self.call_later(prompt.action_submit)
        prompt.focus()

    async def _run_slash_command(self, value: str) -> None:
        command, _, argument = value[1:].partition(" ")
        if command.lower() == "addon":
            if self._busy:
                self.add_notice("/addon is unavailable while a turn is running.", "warning")
                return
            if self._agent is None:
                self.add_notice(OFFLINE_HINT, "error")
                return
            skill_path = BUNDLED_SKILLS / "addon-authoring" / "SKILL.md"
            prompt = (
                "Read the Symphony addon-authoring skill at the path below with read_file and follow it, then create or improve a "
                "user addon for this request. Use the supported addon API and user addon "
                "directory documented here. Do not modify Symphony's built-in source unless "
                "I explicitly ask.\n\n"
                f"{skill_path}"
            )
            if argument.strip():
                prompt += f"\n\nAddon request: {argument.strip()}"
            self._start_turn(QueuedTurn(prompt, prompt, (), ()))
            return
        await self._command_manager.run(value)

    def add_update(self, text: str, hint: str = "", *, sticky: bool = False) -> None:
        """Show a banner above the composer. Sticky banners stay until replaced."""
        # The base screen, not a modal that is open on top of it.
        overlay = self.screen_stack[0].query_one("#composer-overlay", ComposerOverlay)
        overlay.show(text, hint or DEFAULT_HINT, sticky=sticky)

    def _update_composer_hint(self) -> None:
        """Refresh the footer keyboard hint for the current state."""
        self._set_status("")


class QuestionSurface:
    """Ask-user composer flow mixed into CodingAgentApp."""

    def _show_question(self, payload: Mapping[str, Any]) -> None:
        request_id = str(payload.get("request_id") or "")
        question = str(payload.get("question") or "")
        choices = [str(choice) for choice in payload.get("choices") or []]
        default = str(payload.get("default") or "")
        kind = str(payload.get("kind") or "")
        size = payload.get("bytes")
        if kind == "approval" and isinstance(size, int):
            question = f"{question} ({size:,} bytes)"
        if not request_id or not question:
            self.add_notice("The agent sent an invalid question request.", "error")
            return
        self._pending_question_id = request_id
        self._pending_question_agent_id = str(payload.get("agent_id") or "") if payload.get("parent_id") else ""
        self._pending_question_default = default
        self._ui_state.phase = "paused"
        self._ui_state.detail = "waiting for user"
        self._update_composer_hint()
        menu = self.query_one(
            "#approval-menu" if kind == "approval" else "#slash-menu",
            SlashMenu,
        )
        options = payload.get("question_options") or []
        descriptions = {str(option.get("label", "")): "\n".join(
            str(value) for value in (option.get("description"), option.get("preview")) if value
        ) for option in options if isinstance(option, dict)}
        header = str(payload.get("question_header") or "")
        count = payload.get("question_count")
        index = payload.get("question_index")
        progress = f"Question {index}/{count} · " if isinstance(count, int) and count > 1 else ""
        menu._generative_ui_form = None
        if kind == "generative_ui":
            from coding_agent.tools.generative_ui import GenerativeUIArgs
            try:
                form = GenerativeUIArgs.model_validate(payload.get("ui"))
            except ValueError:
                question += "\nInvalid form schema; this form cannot be submitted. Cancel the run."
            else:
                menu._generative_ui_form = form
                lines = [form.title, form.description, "Enter one JSON object keyed by field ID; omit optional fields."]
                for field in form.fields:
                    detail = f"{field.id}: {field.label} ({field.type}, {'required' if field.required else 'optional'})"
                    if field.type in ("select", "multiselect", "segmented"):
                        detail += " — " + ", ".join(f"{o.label}={o.value!r}" for o in field.options)
                    if field.type == "slider":
                        detail += f" — min {field.min}, max {field.max}, step {field.step}, default {field.default}"
                    if field.type == "rating":
                        detail += f" — whole number from 1 to {int(field.max)}"
                    if field.placeholder:
                        detail += f" — {field.placeholder}"
                    lines.append(detail)
                lines.append('Types: text/textarea, select and segmented = JSON string; number/slider/rating = number; checkbox = true/false; multiselect = array of option values.')
                question = "\n".join(line for line in lines if line)
            choices = []
            default = ""
        menu.set_question(
            f"{progress}{header + ' · ' if header else ''}{question}",
            choices,
            default=default,
            kind=kind,
            descriptions=descriptions,
            multi_select=bool(payload.get("multi_select")),
            tool_name=str(payload.get("tool_name") or ""),
        )
        prompt = self.query_one("#prompt", PromptInput)
        prompt.submit_on_enter = kind == "approval"
        prompt.disabled = False
        # Keep a follow-up the user is already typing; approval choices live
        # in the menu, not in the composer.
        if not prompt.value.strip():
            prompt.value = "" if choices else default
            prompt.cursor_position = len(prompt.value)
        prompt.focus()
        if self._queued_turns:
            self.query_one("#queued-prompt-row", QueuedPrompt).refresh_queue(self._queued_turns)

    async def answer_question(self, answer: str) -> None:
        """Send ``answer`` for the pending question and return the composer to normal input."""
        request_id = self._pending_question_id
        if request_id is None:
            return
        menu = self.query_one("#slash-menu", SlashMenu)
        if menu._question_kind == "generative_ui":
            from coding_agent.tools.generative_ui import validate_submission
            try:
                if menu._generative_ui_form is None:
                    raise ValueError("invalid form schema; cancel the run")
                validate_submission(menu._generative_ui_form, answer)
            except ValueError as exc:
                self.add_notice(f"Invalid form submission: {exc}", "error")
                prompt = self.query_one("#prompt", PromptInput)
                prompt.load_text(answer)
                prompt.focus()
                return
        self._pending_question_id = None
        self._pending_question_agent_id = ""
        self._pending_question_default = ""
        self.query_one("#slash-menu", SlashMenu).set_commands(())
        self.query_one("#approval-menu", SlashMenu).set_commands(())
        from core_harness import Answer

        self.submit_op(Answer(request_id, answer or ""))
        self._ui_state.phase = "thinking" if self._busy else "idle"
        self._ui_state.detail = "resuming" if self._busy else "ready"
        prompt = self.query_one("#prompt", PromptInput)
        prompt.submit_on_enter = True
        prompt.disabled = False
        self._update_composer_hint()
