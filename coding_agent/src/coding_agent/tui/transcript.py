from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional, Sequence, Union

from coding_agent.browser import open_url
from rich.console import Group, RenderableType
from rich.style import Style
from rich.table import Table
from rich.text import Text
from textual import events
from textual.app import ComposeResult
from textual.containers import Container, VerticalScroll
from textual.geometry import Offset
from textual.widget import AwaitMount, Widget
from textual.widgets import Static, TextArea

from coding_agent.tui.blocks import BlockStream, SelectableStatic, close_dangling_markers
from coding_agent.tui.base import ContentModal, ModalBase, ModalCloseButton, ModalScroll
from coding_agent.tui.images import IMAGE_MARKER_RE, ImageAttachment, ImageModal
from coding_agent.tui.mermaid import render_mermaid
from coding_agent.tui.theme import SYMPHONY_COLORS, themed_markdown
from coding_agent.tui.welcome import Welcome


USER_PROMPT_GLYPH = ">"


USER_PROMPT_GUTTER = 3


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
    prose, diagrams = render_mermaid(source)
    markdown = themed_markdown(prose or " ")
    return Group(markdown, *diagrams) if diagrams else markdown


def _overlaps(start: int, end: int, occupied: Sequence[tuple[int, int]]) -> bool:
    return any(
        start < occupied_end and end > occupied_start
        for occupied_start, occupied_end in occupied
    )


class Notice(Static):
    COLORS = {
        "info": "#707070",
        "warning": "#d7a84b",
        "error": "#e06c75",
        "success": "#70a879",
    }

    def __init__(self, text: str, tone: str = "info") -> None:
        self.message_text = text
        color = self.COLORS.get(tone, self.COLORS["info"])
        super().__init__(Text(f"  {text}", style=color), classes=f"notice {tone}")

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
        # Plain Text prevents model-authored markup from being interpreted.
        heading = Text(self.label, style=f"bold {SYMPHONY_COLORS['accent']}")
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
        open_url(self.path.as_uri())
        event.stop()

    def archive_text(self) -> str:
        return f"Artifact: {self.title} ({self.path})"


QUESTION_PREVIEW = 60


def _field(payload: Mapping[str, Any], key: str) -> str:
    value = payload.get(key)
    return value.strip() if isinstance(value, str) else ""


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
