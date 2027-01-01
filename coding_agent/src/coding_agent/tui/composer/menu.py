from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from pathlib import PurePosixPath
from typing import Any

from rich.console import Group
from rich.padding import Padding
from rich.text import Text
from textual import events
from textual.widgets import OptionList
from textual.widgets.option_list import Option

from coding_agent.commands.catalog import (
    LevelOption,
    ModelOption,
    PersonalityOption,
    SlashCommand,
)
from coding_agent.tui.responsive import NARROW_WIDTH
from coding_agent.tui.screens.files import FileOption
from coding_agent.tui.screens.threads import ThreadOption
from coding_agent.tui.theme import SYMPHONY_COLORS

APPROVAL_TOOLS: dict[str, tuple[str, str, str]] = {
    "bash": ("Bash", "Run this command?", "$ "),
    "web_search": ("Web Search", "Search the web?", ""),
    "mcp": ("MCP", "Call this MCP tool?", ""),
    "write_file": ("Write", "", ""),
    "generate_image": ("Image", "", ""),
    "patch": ("Update", "", ""),
}

APPROVAL_CHOICES: dict[str, tuple[str, str]] = {
    "Allow once": ("#8fc49a", "just this call"),
    "Allow for session": ("#7fb4ca", "allow this exact command/tool for this session"),
    "Always allow": ("#e0b66b", "auto mode: stop asking for anything this session"),
    "Deny": ("#df8b91", "skip it; the agent is told no"),
}

_SUBJECT = re.compile(r"`([^`]*)`")


def _quoted_block(lines: Sequence[str], *, bar: str, prefix: str = "") -> Text:
    block = Text()
    for index, line in enumerate(lines):
        if index:
            block.append("\n")
        block.append(" ┃ ", style=bar)
        if prefix:
            block.append(prefix if index == 0 else " " * len(prefix), style="#8a8a8a")
        block.append(line, style="#d8d8d8")
    return block


def _recommended_parts(label: str, recommended: frozenset[str]) -> tuple[str, str]:
    trimmed = label.rstrip()
    suffix = "(recommended)"
    if trimmed.lower().endswith(suffix):
        return trimmed[: len(trimmed) - len(suffix)].rstrip(), trimmed[len(trimmed) - len(suffix):]
    if label in recommended:
        return label, "(Recommended)"
    return label, ""


class SlashMenu(OptionList):
    _files_cache: tuple[FileOption, ...] | None = None
    _matches_cache: dict[tuple[str, str], tuple[Option, ...]] = {}

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, markup=False, **kwargs)
        self.selected_index = 0
        self._option_offset = 0
        self._commands: tuple[SlashCommand, ...] = ()
        self._models: tuple[ModelOption, ...] = ()
        self._personalities: tuple[PersonalityOption, ...] = ()
        self._efforts: tuple[LevelOption, ...] = ()
        self._files: tuple[FileOption, ...] = ()
        self._threads: tuple[ThreadOption, ...] = ()
        self._questions: tuple[str, ...] = ()
        self._question_text = ""
        self._question_kind = ""
        self._question_tool = ""
        self._question_header = ""
        self._question_index: int | None = None
        self._question_count: int | None = None
        self._question_descriptions: dict[str, str] = {}
        self._question_recommended: frozenset[str] = frozenset()
        self._question_tabs: tuple[tuple[str, str], ...] = ()
        self._question_details: tuple[tuple[str, str, str], ...] = ()
        self._question_hint_text = ""
        self._multi_select = False
        self._selected_questions: set[str] = set()
        self._current_model = ""
        self._current_personality = ""
        self._current_effort = ""
        self._stacked = False
        self._rows: list[Text | Group] = []
        self._expanded = 0

    @property
    def _narrow(self) -> bool:
        return self.is_attached and self.app.size.width < NARROW_WIDTH

    def on_resize(self) -> None:
        if self.display and self._narrow != self._stacked:
            self._render_options()

    def _paired_row(self, lead: Text, detail: str, *, style: str, pad: str = "") -> Text | Group:
        if not detail:
            return lead
        if self._narrow:
            lead.no_wrap, lead.overflow = True, "ellipsis"
            indent = len(lead.plain) - len(lead.plain.lstrip()) + 2
            return Group(lead, Padding(Text(detail, style=style), (0, 0, 0, indent)))
        lead.append(pad)
        lead.append(detail, style=style)
        return lead

    @property
    def selected_value(self) -> str:
        if self._files:
            return f"@{self._files[self.selected_index].path}"
        if self._threads:
            return f"#{self._threads[self.selected_index].handle}"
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
    def is_thread_selector(self) -> bool:
        return bool(self._threads)

    @property
    def _choice_count(self) -> int:
        return (
            len(self._files)
            or len(self._threads)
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
        selected_index = min(
            max(0, self.selected_index + offset), self._choice_count - 1
        )
        if selected_index != self.selected_index:
            self.selected_index = selected_index
            self.highlighted = selected_index + self._option_offset

    def select_option_index(self, option_index: int) -> bool:
        selected_index = option_index - self._option_offset
        if not 0 <= selected_index < self._choice_count:
            return False
        self.selected_index = selected_index
        self.highlighted = option_index
        return True

    def on_option_list_option_highlighted(
        self, event: OptionList.OptionHighlighted
    ) -> None:
        selected_index = event.option_index - self._option_offset
        if 0 <= selected_index < self._choice_count:
            self.selected_index = selected_index
            if self._stacked:
                self._expand(selected_index)

    def _row_prompt(self, index: int) -> Text | Group:
        row = self._rows[index]
        if self._stacked and index != self._expanded and isinstance(row, Group):
            return row.renderables[0]
        return row

    def _expand(self, index: int) -> None:
        previous, self._expanded = self._expanded, index
        for changed in {previous, index}:
            if changed < len(self._rows):
                self.replace_option_prompt_at_index(changed + self._option_offset, self._row_prompt(changed))
        self.scroll_to_highlight()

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
        efforts: tuple[LevelOption, ...] = (),
        files: tuple[FileOption, ...] = (),
        threads: tuple[ThreadOption, ...] = (),
        questions: tuple[str, ...] = (),
        question_text: str = "",
        question_kind: str = "",
        question_header: str = "",
        question_index: int | None = None,
        question_count: int | None = None,
        question_recommended: frozenset[str] = frozenset(),
        question_tabs: tuple[tuple[str, str], ...] = (),
        question_details: tuple[tuple[str, str, str], ...] = (),
        question_hint: str = "",
        selected_index: int = 0,
    ) -> None:
        self._commands = commands
        self._models = models
        self._personalities = personalities
        self._efforts = efforts
        self._files = files
        self._threads = threads
        self._questions = questions
        self._question_text = question_text
        self._question_kind = question_kind
        self._question_header = question_header
        self._question_index = question_index
        self._question_count = question_count
        self._question_recommended = question_recommended
        self._question_tabs = question_tabs
        self._question_details = question_details
        self._question_hint_text = question_hint
        self.selected_index = selected_index
        is_question = bool(question_text) and question_kind != "approval"
        self.set_class(question_kind == "approval", "permission-menu")
        self.set_class(is_question, "question-menu")
        if question_kind == "approval":
            self.border_title = self.approval_label()
        elif is_question:
            self.border_title = Text(self.question_label())
        else:
            self.border_title = None
        self.set_class(bool(files or threads), "file-menu")

        if self._choice_count or question_text:
            self._render_options()
        elif self.display:
            self._hide()

    def _hide(self) -> None:
        self._option_offset = 0
        self.clear_options()
        self.remove_class("permission-menu")
        self.remove_class("question-menu")
        self.remove_class("file-menu")
        self.border_title = None
        self._question_tool = ""
        self._question_header = ""
        self._question_index = None
        self._question_count = None
        self._question_recommended = frozenset()
        self._question_tabs = ()
        self._question_details = ()
        self._question_hint_text = ""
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

    def set_efforts(self, efforts: tuple[LevelOption, ...], current: str = "") -> None:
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

    def set_threads(self, threads: tuple[ThreadOption, ...]) -> None:
        self._replace_choices(threads=threads)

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
        header: str = "",
        index: int | None = None,
        count: int | None = None,
        recommended: Iterable[str] = (),
        checked: Iterable[str] = (),
        tabs: Iterable[tuple[str, str]] = (),
        details: Iterable[tuple[str, str, str]] = (),
        hint: str = "",
    ) -> None:
        self._question_tool = tool_name
        self._question_descriptions = descriptions or {}
        self._multi_select = multi_select
        self._selected_questions = set(checked)
        marked = frozenset(str(label) for label in recommended)
        if default in choices:
            selected_index = choices.index(default)
        else:
            selected_index = next(
                (index for index, choice in enumerate(choices) if _recommended_parts(choice, marked)[1]),
                0,
            )
        self._replace_choices(
            questions=tuple(choices),
            question_text=question,
            question_kind=kind,
            question_header=header,
            question_index=index,
            question_count=count,
            question_recommended=marked,
            question_tabs=tuple(tabs),
            question_details=tuple(details),
            question_hint=hint,
            selected_index=selected_index,
        )

    def _render_options(self) -> None:
        self._stacked = self._narrow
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
        if self._threads:
            self._set_rendered_options(
                rows,
                headers=[Text("  THREADS", style="#666666")],
                hint="  ↑↓ select   Tab link   Enter link",
            )
            return
        self._set_rendered_options(
            rows, hint="   ↑/↓ select  ·  Enter choose  ·  Tab complete"
        )

    def _question_rows(self) -> tuple[list[Text | Group], list[Text], str]:
        if self._question_kind == "approval":
            rows = [self._approval_choice(choice) for choice in self._questions]
            return rows, self._approval_headers(), " ↑↓ choose  ·  Enter confirm  ·  Esc deny"

        column = self._question_column()
        rows = [self._question_choice(choice, column) for choice in self._questions]
        return rows, self._question_headers(), self._question_hint()

    def _question_headers(self) -> list[Text]:
        lines = self._question_text.splitlines() or [self._question_text]
        headers: list[Text] = []
        if self._question_tabs and not self._narrow:
            headers.append(self._tabs_row())
        headers.append(Text(f" {lines[0]}", style="bold #e8e8e8"))
        if len(lines) > 1:
            headers.append(_quoted_block(lines[1:], bar="#7a5cc7"))
        if self._question_details:
            headers.append(Text(""))
            headers.extend(self._detail_rows())
        headers.append(Text(""))
        return headers

    def _tabs_row(self) -> Text:
        tabs = self._question_tabs
        width = self.app.size.width if self.is_attached else 100
        room = max(24, width - 10) - 7 - 3 * (len(tabs) - 1) - 2 * len(tabs)
        limit = max(4, min(14, room // max(len(tabs), 1)))
        row = Text(" ←  ", style="#6e6e6e")
        for index, (label, state) in enumerate(tabs):
            if index:
                row.append("   ")
            text = label if len(label) <= limit else f"{label[: limit - 1]}…"
            if state == "current":
                row.append("▸ ", style="bold #c9a7ff")
                row.append(text, style="bold #c9a7ff")
            elif state == "answered":
                row.append("✓ ", style="#8fc49a")
                row.append(text, style="#8fc49a")
            else:
                row.append("○ ", style="#8a8a8a")
                row.append(text, style="#8a8a8a")
        row.append("  →", style="#6e6e6e")
        return row

    def _detail_rows(self) -> list[Text]:
        widest = max((len(label) for label, _, _ in self._question_details), default=0)
        column = min(max(18, widest + 2), 32)
        rows: list[Text] = []
        for label, value, tone in self._question_details:
            row = Text(" ")
            row.append(label, style="bold #e8e8e8")
            row.append(" " * max(2, column - len(label)))
            row.append(value, style="#e0b66b" if tone == "missing" else "#7e7e7e")
            rows.append(row)
        return rows

    def _question_column(self) -> int:
        prefix = 4 if self._multi_select else 0
        widest = max(
            (prefix + self._question_label_width(choice) for choice in self._questions),
            default=0,
        )
        return min(max(20, widest + 2), 34)

    def _question_label_width(self, choice: str) -> int:
        base, suffix = _recommended_parts(choice, self._question_recommended)
        return len(base) + (len(suffix) + 1 if suffix else 0)

    def _question_hint(self) -> str:
        if self._question_hint_text:
            return self._question_hint_text
        if not self._questions:
            return " Type your answer  ·  Enter submit"
        if self._multi_select:
            return " ↑↓ move  ·  Space toggle  ·  Enter submit  ·  type your own answer"
        return " ↑↓ choose  ·  Enter confirm  ·  type your own answer"

    def _question_choice(self, choice: str, column: int) -> Text | Group:
        checked = choice in self._selected_questions
        mark = ("[x] " if checked else "[ ] ") if self._multi_select else ""
        base, suffix = _recommended_parts(choice, self._question_recommended)
        label = Text(" ")
        if mark:
            label.append(mark, style="bold #8fc49a" if checked else "#8a8a8a")
        label.append(base or choice, style="bold #e8e8e8")
        if suffix:
            label.append(f" {suffix}", style="bold #8fc49a")
        detail = self._question_descriptions.get(choice, "")
        if not detail:
            return label
        lines = detail.splitlines() or [detail]
        width = len(mark) + self._question_label_width(choice)
        if self._narrow:
            indent = len(mark) + 3
            return Group(label, Padding(Text("\n".join(lines), style="#7e7e7e"), (0, 0, 0, indent)))
        padding = max(2, column - width)
        label.append(" " * padding)
        label.append(lines[0], style="#7e7e7e")
        indent = 1 + width + padding
        for line in lines[1:]:
            label.append("\n" + " " * indent)
            label.append(line, style="#7e7e7e")
        return label

    def _approval_choice(self, choice: str) -> Text | Group:
        colour, meaning = APPROVAL_CHOICES.get(choice, ("#c5c5c5", ""))
        row = Text(" ")
        row.append(choice if self._narrow else f"{choice:<20}", style=f"bold {colour}")
        return self._paired_row(row, meaning, style="#6e6e6e")

    def _choice_rows(self) -> list[Text | Group]:
        if self._files:
            return [self._file_row(file) for file in self._files]
        if self._threads:
            return [self._thread_row(thread) for thread in self._threads]
        if self._models:
            return [self._model_row(model) for model in self._models]
        if self._personalities:
            return [
                self._described_row(
                    f"{'●' if item.id == self._current_personality else '○'} {item.id}",
                    item.description,
                    27,
                )
                for item in self._personalities
            ]
        if self._efforts:
            return [
                self._described_row(
                    f"{'●' if effort.id == self._current_effort else '○'} {effort.label}",
                    effort.description,
                    27,
                )
                for effort in self._efforts
            ]
        return [
            self._described_row(command.usage, command.description, 22)
            for command in self._commands
        ]

    def _model_row(self, model: ModelOption) -> Text | Group:
        current = model.id == self._current_model
        name = model.label or model.id.split(":", 1)[-1]
        provider = model.id.split(":", 1)[0]
        row = Text("  ▸ " if current else "    ", style=f"bold {SYMPHONY_COLORS['accent']}")
        row.append(name, style="bold #ededed" if current else "#d0d0d0")
        meta = provider
        if model.description and model.description != provider:
            meta = f"{provider}  {model.description.split('·', 1)[-1].strip()}"
        return self._paired_row(row, meta, style="#737373", pad="   ")

    def _described_row(self, label: str, description: str, column: int) -> Text | Group:
        if not self._narrow:
            label = f"{label:<{column + 2 if label[0] in '●○' else column}}"
        row = Text(f"   {label}", style="bold #c5c5c5")
        return self._paired_row(row, description, style="#858585")

    def _file_row(self, file: FileOption) -> Text | Group:
        path = PurePosixPath(file.path)
        parent = "" if str(path.parent) == "." else f"{path.parent}/"
        row = Text("  @  ", style="#7085ba")
        if self._narrow:
            row.append(path.name, style="#d0d0d0")
            return self._paired_row(row, parent, style="#737373")
        row.append(parent, style="#737373")
        row.append(path.name, style="#d0d0d0")
        occupied = 5 + len(parent) + len(path.name)
        row.append(" " * max(3, 58 - occupied))
        row.append(file.description, style="#5f5f5f")
        return row

    def _thread_row(self, thread: ThreadOption) -> Text | Group:
        if self._narrow:
            row = Text("  #  ", style="#7085ba")
            row.append(thread.title, style="#d0d0d0")
            return self._paired_row(row, thread.description, style="#5f5f5f")
        title = Text(thread.title, style="#d0d0d0", no_wrap=True)
        title.truncate(50, overflow="ellipsis", pad=True)
        row = Text("  #  ", style="#7085ba")
        row.append_text(title)
        row.append(f"   {thread.description}", style="#5f5f5f")
        return row

    def _set_rendered_options(
        self,
        rows: list[Text | Group],
        *,
        headers: list[Text] | None = None,
        hint: str,
    ) -> None:
        headers = headers or []
        self._option_offset = len(headers)
        options = [Option(header, disabled=True) for header in headers]
        self._rows = rows
        self.selected_index = min(self.selected_index, max(len(rows) - 1, 0))
        self._expanded = self.selected_index
        options.extend(
            Option(self._row_prompt(index), id=f"choice-{index}") for index in range(len(rows))
        )
        if self._stacked and rows:
            if self._question_tabs:
                hint = " space toggle  ·  enter next" if self._multi_select else ""
            elif self._multi_select and self._question_text:
                hint = " space toggle  ·  enter submit"
            else:
                hint = ""
        if hint:
            options.append(Option(Text(hint, style="#505050"), disabled=True))
        self.set_options(options)
        if rows:
            self.highlighted = self.selected_index + self._option_offset
        self.display = True

    def _approval_headers(self) -> list[Text]:
        summary, _, detail = self._question_text.partition("\n")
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
            headers.append(_quoted_block(subject.splitlines() or [subject], bar="#a77f3d", prefix=prefix))
        headers.append(Text(""))
        return headers

    def approval_label(self) -> str:
        return APPROVAL_TOOLS.get(self._question_tool, ("Permission", "", ""))[0] or "Permission"

    def question_label(self) -> str:
        header = self._question_header.strip()
        progress = (
            f"{self._question_index} of {self._question_count}"
            if self._question_count and self._question_count > 1 and self._question_index else ""
        )
        if header and progress:
            return f"{header} · {progress}"
        if header:
            return header
        if progress:
            return f"Question {progress}"
        return "Question"
