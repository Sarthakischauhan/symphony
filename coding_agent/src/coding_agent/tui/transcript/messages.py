from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Sequence

from rich.console import Group, RenderableType
from rich.style import Style
from rich.table import Table
from rich.text import Text
from textual.widget import Widget
from textual.widgets import Static, TextArea

from coding_agent.tui.base import ContentModal
from coding_agent.tui.blocks import BlockStream, SelectableStatic, close_dangling_markers
from coding_agent.tui.images import IMAGE_MARKER_RE, ImageAttachment, ImageModal
from coding_agent.tui.mermaid import render_mermaid
from coding_agent.tui.theme import SYMPHONY_COLORS

USER_PROMPT_GLYPH = ">"

USER_PROMPT_GUTTER = 3

QUESTION_PREVIEW = 60


def return_composer_focus(widget: Widget) -> None:
    try:
        prompt = widget.app.query_one("#prompt", TextArea)
    except Exception:
        return
    if prompt.disabled or not prompt.display:
        return
    prompt.focus()


def compact_json(value: Mapping[str, Any]) -> str:
    if not value:
        return ""
    return json.dumps(value, ensure_ascii=False, separators=(", ", ": "))


def clip_text(value: Any, limit: int = 420) -> str:
    text = str(value or "").strip()
    if len(text) <= limit:
        return text
    return f"{text[:limit].rstrip()}…"


def preview_text(value: Any, limit: int = 180) -> str:
    text = str(value)
    return text if len(text) <= limit else f"{text[:limit]}…"


class UserMessage(SelectableStatic):
    COMPACT_PASTE_AFTER = 100

    def __init__(
        self,
        content: str,
        *,
        pasted_chunks: tuple[str, ...] = (),
        images: Sequence[ImageAttachment] = (),
    ) -> None:
        self.message_text = content
        self._hidden_content: dict[str, str] = {}
        self._images = {image.number: image for image in images}
        super().__init__(
            self._with_prompt_glyph(self._compact_content(content, pasted_chunks)),
            classes="message user-message",
        )

    def archive_text(self) -> str:
        return f"USER\n{self.message_text}"

    @staticmethod
    def _with_prompt_glyph(content: Text) -> Table:
        row = Table.grid(expand=True, padding=0)
        row.add_column(width=USER_PROMPT_GUTTER, no_wrap=True)
        row.add_column(ratio=1)
        row.add_row(
            Text(USER_PROMPT_GLYPH, style="bold " + SYMPHONY_COLORS["accent"]),
            content,
        )
        return row

    def _compact_content(self, content: str, pasted_chunks: tuple[str, ...]) -> Text:
        self._hidden_content.clear()
        replacements: list[tuple[int, int, Text]] = []
        occupied: list[tuple[int, int]] = []

        for chunk in pasted_chunks:
            candidates = (chunk, chunk.strip(), chunk.lstrip(), chunk.rstrip())
            displayed_chunk = next(
                (candidate for candidate in candidates if candidate in content),
                "",
            )
            if (
                len(displayed_chunk) <= self.COMPACT_PASTE_AFTER
                and "\n" not in displayed_chunk
                and "\r" not in displayed_chunk
            ):
                continue
            start = content.find(displayed_chunk)
            while start >= 0 and _overlaps(start, start + len(displayed_chunk), occupied):
                start = content.find(displayed_chunk, start + 1)
            if start < 0:
                continue
            end = start + len(displayed_chunk)
            key = str(len(self._hidden_content))
            self._hidden_content[key] = displayed_chunk
            occupied.append((start, end))
            replacements.append(
                (
                    start,
                    end,
                    Text(
                        f"[{len(displayed_chunk):,} chars]",
                        style=Style(
                            color=SYMPHONY_COLORS["function"],
                            bold=True,
                            underline=True,
                            meta={"@click": f"open_content('{key}')"},
                        ),
                    ),
                )
            )

        for match in IMAGE_MARKER_RE.finditer(content):
            number = match.group(1)
            if number not in self._images:
                continue
            start, end = match.span()
            if _overlaps(start, end, occupied):
                continue
            occupied.append((start, end))
            replacements.append(
                (
                    start,
                    end,
                    Text(
                        match.group(0),
                        style=Style(
                            color=SYMPHONY_COLORS["function"],
                            bold=True,
                            underline=True,
                            meta={"@click": f"open_image('{number}')"},
                        ),
                    ),
                )
            )

        if not replacements:
            return Text(content)

        display = Text()
        cursor = 0
        for start, end, chip in sorted(replacements, key=lambda item: item[0]):
            display.append(content[cursor:start])
            display.append(chip)
            cursor = end
        display.append(content[cursor:])
        return display

    def action_open_content(self, key: str) -> None:
        content = self._hidden_content.get(key)
        if content is not None:
            self.app.push_screen(ContentModal(content))

    def action_open_image(self, number: str) -> None:
        image = self._images.get(number)
        if image is not None:
            self.app.push_screen(ImageModal(image))


class AssistantMessage(BlockStream):
    def __init__(self, content: str = "", *, streaming: bool = False) -> None:
        super().__init__(content, final=not streaming, classes="message assistant-message")

    @property
    def message_text(self) -> str:
        return self.text

    @property
    def streaming(self) -> bool:
        return not self.final

    def set_content(self, content: str, *, streaming: bool = False) -> None:
        self.set_text(content, final=not streaming)

    def finish_stream(self) -> None:
        self.set_text(self.text, final=True)

    def render_block(self, source: str, *, final: bool) -> RenderableType:
        return render_markdown(source if final else close_dangling_markers(source))

    def archive_text(self) -> str:
        return self.text


def render_markdown(source: str) -> RenderableType:
    from coding_agent.tui import transcript

    prose, diagrams = render_mermaid(source)
    markdown = transcript.themed_markdown(prose or " ")
    return Group(markdown, *diagrams) if diagrams else markdown


_NOTICE_PREFIXES: tuple[tuple[str, str], ...] = (
    ("Background job ", "Background job"),
    ("Background work ", "Background"),
    ("Subagent ", "Subagent"),
    ("auto-approved ", "Approved"),
    ("Auto-approved ", "Approved"),
    ("auto-denied ", "Denied"),
    ("Auto-denied ", "Denied"),
    ("auto-skipped ", "Skipped"),
    ("Auto-skipped ", "Skipped"),
)

_NOTICE_GLYPHS: dict[str, str] = {
    "Approvals": "◈",
    "Approved": "✓",
    "Denied": "×",
    "Skipped": "·",
    "Background job": "↻",
    "Background": "↻",
    "Subagent": "↳",
    "MCP": "◇",
    "Question": "?",
}


def split_notice(text: str) -> tuple[str, str]:
    stripped = text.strip()
    if "\n" in stripped:
        return "", text
    for prefix, label in _NOTICE_PREFIXES:
        if stripped.startswith(prefix):
            return label, stripped[len(prefix) :].strip()
    if " · " in stripped:
        head, detail = stripped.split(" · ", 1)
        head = head.strip()
        if head and len(head) <= 28:
            return head, detail.strip()
    return "", text


class Notice(Static):
    COLORS = {
        "info": "#707070",
        "warning": "#d7a84b",
        "error": "#e06c75",
        "success": "#70a879",
    }
    TAG_COLORS = {
        "info": "#8ab4cf",
        "warning": "#d7a84b",
        "error": "#d66b73",
        "success": "#72a57a",
    }
    DETAIL_COLORS = {
        "info": "#a2adb8",
        "warning": "#c9b88a",
        "error": "#d66b73",
        "success": "#a2adb8",
    }

    def __init__(
        self,
        text: str,
        tone: str = "info",
        *,
        foldable: bool | None = None,
    ) -> None:
        self.message_text = text
        self.tone = tone
        self.foldable = (tone != "error") if foldable is None else foldable
        super().__init__(self._format_notice(text, tone), classes=f"notice {tone}")

    @classmethod
    def _format_notice(cls, text: str, tone: str) -> Text:
        label, detail = split_notice(text)
        tag_color = cls.TAG_COLORS.get(tone, cls.TAG_COLORS["info"])
        detail_color = cls.DETAIL_COLORS.get(tone, cls.DETAIL_COLORS["info"])
        if not label:
            color = cls.COLORS.get(tone, cls.COLORS["info"])
            return Text(f"· {text}", style=color)
        glyph = _NOTICE_GLYPHS.get(label, "·")
        rendered = Text()
        rendered.append(f"{glyph} ", style=tag_color)
        rendered.append(label, style=f"bold {tag_color}")
        if detail:
            rendered.append(" · ", style="#5f6b75")
            rendered.append(detail, style=detail_color)
        return rendered

    def archive_text(self) -> str:
        return self.message_text


class RunSummary(Static):
    def __init__(
        self,
        summary: str,
        *,
        label: str = "Summary",
        event_type: str = "run_summary",
    ) -> None:
        self.summary = summary
        self.label = label
        if event_type == "turn_recap":
            super().__init__(self._recap_content(), classes="message turn-recap")
        else:
            heading = Text(f"◆  {label}  ·  {event_type}", style="bold #c5a9e6")
            body = Text(summary, style="#c2b5cf")
            super().__init__(Group(heading, body), classes="message run-summary")

    def _recap_content(self) -> Group:
        heading = Text(f"{self.label}\n", style=f"bold {SYMPHONY_COLORS['accent']}")
        body = Text(self.summary, style=SYMPHONY_COLORS["subtext"])
        return Group(heading, body)

    def refresh_theme(self) -> None:
        if self.has_class("turn-recap"):
            self.update(self._recap_content())

    def on_mount(self) -> None:
        self.refresh_theme()

    def archive_text(self) -> str:
        return f"{self.label}\n{self.summary}"


def display_path(path: Path) -> str:
    home = Path.home()
    return f"~/{path.relative_to(home)}" if path.is_relative_to(home) else str(path)


class ArtifactRow(Static):
    def __init__(self, title: str, detail: str, path: Path) -> None:
        self.title = title
        self.path = path
        text = Text("  Artifact: ", style=SYMPHONY_COLORS["muted"])
        text.append(title, style=f"bold {SYMPHONY_COLORS['foreground']}")
        text.append(f"  {detail}\n", style=SYMPHONY_COLORS["muted"])
        text.append(f"    {display_path(path)}", style=f"underline {SYMPHONY_COLORS['muted_dim']}")
        super().__init__(text, classes="artifact")
        self.tooltip = f"Open {path}"

    def on_click(self, event: Any) -> None:
        from coding_agent.tui import transcript

        transcript.open_url(self.path.as_uri())
        event.stop()

    def archive_text(self) -> str:
        return f"Artifact: {self.title} ({self.path})"


def decision_text(payload: Mapping[str, Any]) -> str:
    kind = _field(payload, "kind")
    if kind == "ask_user":
        question = clip_text(_field(payload, "question"), QUESTION_PREVIEW)
        return " · ".join(part for part in ("auto-skipped question", "unattended", question) if part)
    tool = _field(payload, "tool") or "tool"
    rule = _field(payload, "rule")
    decision = _field(payload, "decision")
    if decision == "allow":
        return f"auto-approved {tool}" + (f" · {rule}" if rule else "")
    if decision == "deny":
        return f"auto-denied {tool}" + (f" · rule {rule}" if rule else "")
    return f"auto decision · {tool}"


def _overlaps(start: int, end: int, occupied: Sequence[tuple[int, int]]) -> bool:
    return any(
        start < occupied_end and end > occupied_start
        for occupied_start, occupied_end in occupied
    )


def _field(payload: Mapping[str, Any], key: str) -> str:
    value = payload.get(key)
    return value.strip() if isinstance(value, str) else ""
