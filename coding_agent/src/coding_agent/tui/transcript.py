"""The conversation transcript: message rows, the scroll container and its virtual window, and the app mixin that mounts rows."""
from __future__ import annotations

import json
import re
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any, Iterable, Optional, Sequence

from coding_agent.browser import open_url
from rich.console import Console, ConsoleOptions, Group, RenderResult
from rich.segment import Segment
from rich.style import Style
from rich.table import Table
from rich.text import Text
from textual import events
from textual.app import ComposeResult
from textual.await_remove import AwaitRemove
from textual.containers import Container, VerticalScroll
from textual.geometry import Offset
from textual.selection import Selection
from textual.strip import Strip
from textual.timer import Timer
from textual.widget import Widget
from textual.widgets import Static, TextArea

from coding_agent.tui.base import ContentModal, ModalBase, ModalCloseButton, ModalScroll
from coding_agent.tui.images import IMAGE_MARKER_RE, ImageAttachment, ImageModal
from coding_agent.tui.theme import SYMPHONY_COLORS, themed_markdown
from coding_agent.tui.welcome import Welcome

if TYPE_CHECKING:
    pass


USER_PROMPT_GLYPH = ">"


USER_PROMPT_GUTTER = 3


def return_composer_focus(widget: Widget) -> None:
    """Give the prompt its caret back after a transcript click.

    Tool and thought headers are focusable so Enter and Space can toggle them.
    A pointer click focuses that header, and Textual hides the ``TextArea``
    caret until ``#prompt`` is focused again. Keyboard focus is left alone.
    """
    try:
        prompt = widget.app.query_one("#prompt", TextArea)
    except Exception:
        return
    if prompt.disabled or not prompt.display:
        return
    prompt.focus()


def _extract_selection(lines: list[str], selection: Selection) -> str:
    """Extract a selection from rendered lines.

    ``Selection.extract`` indexes ``start.y`` with no bounds check. Both ends
    of a drag can sit on the row below a one-line widget (a collapsed tool
    summary), and that raises ``IndexError``. That span overlaps no rendered
    line, so it is empty. Every other span is Textual's.
    """
    if not lines:
        return ""
    start, end = selection
    # extract indexes start.y unchecked once it equals the clamped end.y.
    # That is a drag whose offsets both sit on the row below the rendered
    # lines (a collapsed one-line tool summary). It overlaps nothing.
    if (
        start is not None
        and end is not None
        and start.y >= len(lines)
        and end.y >= len(lines)
    ):
        return ""
    return selection.extract("\n".join(lines))


class SelectableStatic(Static):
    """Selectable Rich content using Textual's dirty-region render cache."""

    ALLOW_SELECT = True

    def _invalidate_render_cache(self, *, layout: bool = False) -> None:
        self.refresh(layout=layout)

    def _update_fitted(self, content: object) -> None:
        """Repaint, and relayout only when the fitted height actually changes.

        Streaming text and tool rows use ``height: auto``. Textual relayouts
        the whole screen whenever content is replaced, even if the widget
        stays the same number of lines. Measuring the new visual once is far
        cheaper than that pass, and a same-height update only dirties paint.
        """
        width = self.content_size.width or self.container_size.width
        before = self.content_size.height if width and self.is_mounted else None
        self.update(content, layout=False)
        if before is None or not width:
            self.refresh(layout=True)
            return
        try:
            after = self.get_content_height(self.size, self.region.size, width)
        except Exception:
            self.refresh(layout=True)
            return
        if after != before:
            self.refresh(layout=True)

    def freeze_render(self) -> None:
        """Compatibility hook for transcript completion; rendering remains lazy.

        Textual caches rendered strips until content, size, or styles change.
        Its _render_content() populates that cache in place and returns None;
        eagerly calling it here would re-render even clean, completed messages.
        """

    def get_selection(self, selection: Selection) -> tuple[str, str] | None:
        # Extract from the exact rendered strips so Rich renderables (Markdown,
        # Groups, Tables, and other non-Text visuals) are selectable too.
        if self._dirty_regions:
            self._render_content()
        lines = [line.text.rstrip() for line in self._render_cache.lines]
        return _extract_selection(lines, selection), "\n"

    def render_line(self, y: int) -> Strip:
        """Attach Textual's selection offsets to every rendered cell."""
        line = super().render_line(y)
        selection = self.text_selection
        if selection is not None and (span := selection.get_span(y)) is not None:
            # RichVisual ignores Textual's selection render options. Paint the
            # selected characters ourselves, without modifying cached strips.
            start, end = span
            if end == -1:
                end = len(line.text)
            highlight = Style(bgcolor=SYMPHONY_COLORS["overlay"])
            segments = []
            offset = 0
            for segment in line:
                text, style, control = segment
                left = max(0, min(len(text), start - offset))
                right = max(left, min(len(text), end - offset))
                if left:
                    segments.append(Segment(text[:left], style, control))
                if right > left:
                    segments.append(Segment(text[left:right], (style or Style()) + highlight, control))
                if right < len(text):
                    segments.append(Segment(text[right:], style, control))
                offset += len(text)
            line = Strip(segments, line.cell_length)
        return line.apply_offsets(0, y)


def compact_json(value: Mapping[str, Any]) -> str:
    """Serialize a mapping compactly for single-line UI summaries."""
    if not value:
        return ""
    return json.dumps(value, ensure_ascii=False, separators=(", ", ": "))


def clip_text(value: Any, limit: int = 420) -> str:
    """Trim text to a display limit while preserving a visual ellipsis."""
    text = str(value or "").strip()
    if len(text) <= limit:
        return text
    return f"{text[:limit].rstrip()}…"


def preview_text(value: Any, limit: int = 180) -> str:
    """Trim an event value for a short notice message."""
    text = str(value)
    return text if len(text) <= limit else f"{text[:limit]}…"


class UserMessage(SelectableStatic):
    """A user prompt with long pasted chunks and images hidden behind compact links."""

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
        """Lay the prompt text beside an accent `>` so wrapped lines stay aligned."""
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


class AssistantMessage(SelectableStatic):
    def __init__(
        self, content: str = "", *, streaming: bool = False
    ) -> None:
        self._streaming = False
        self._markdown = None
        self.message_text = ""
        super().__init__(classes="message assistant-message")
        self.set_content(content, streaming=streaming)

    def set_content(self, content: str, *, streaming: bool = False) -> None:
        if content == self.message_text and (
            (streaming and self._streaming)
            or (not streaming and not self._streaming and self._markdown is not None)
        ):
            return
        self.message_text = content
        self._streaming = streaming
        if streaming:
            self._markdown = None
            body: object = Text(content or " ")
        else:
            self._markdown = DeferredMarkdown(content or " ")
            body = self._markdown
        # Finishing the stream swaps plain text for markdown. That is a new
        # visual even when the source text is the same, so it lays out.
        if streaming:
            self._update_fitted(Group(body))
        else:
            self._invalidate_render_cache(layout=True)
            self.update(Group(body))

    def on_click(self, event: events.Click) -> None:
        """Open the http(s) link under the pointer. Other clicks select text."""
        href = _link_at(self.message_text, event)
        if href is None:
            return
        open_url(href)
        event.stop()

    @property
    def streaming(self) -> bool:
        """The reply is still arriving (plain text); False once it renders as markdown."""
        return self._streaming

    def finish_stream(self) -> None:
        if self._streaming:
            self.set_content(self.message_text)
        self.freeze_render()

    def archive_text(self) -> str:
        return self.message_text


_LINK = re.compile(r"\[([^\]]+)\]\((https?://[^)\s]+)\)|(https?://[^\s)]+)")


def _link_at(content: str, event: events.Click) -> str | None:
    """Return the http(s) target on the clicked line, if the pointer is on it."""
    line_index = event.y
    lines = (content or "").splitlines()
    if not 0 <= line_index < len(lines):
        # A click without a row still opens the only link in a short message.
        found = [match.group(2) or match.group(3) for match in _LINK.finditer(content or "")]
        return found[0] if len(found) == 1 else None
    line = lines[line_index]
    column = event.x
    for match in _LINK.finditer(line):
        if match.start() <= column <= match.end():
            return match.group(2) or match.group(3)
    return None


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
    """User-message-like purple block for a summary emitted during a run."""

    def __init__(
        self,
        summary: str,
        *,
        label: str = "Summary",
        event_type: str = "run_summary",
    ) -> None:
        self.summary = summary
        self.label = label
        heading = Text(f"◆  {label}  ·  {event_type}", style="bold #c5a9e6")
        body = Text(summary, style="#c2b5cf")
        super().__init__(Group(heading, body), classes="message run-summary")

    def archive_text(self) -> str:
        return f"{self.label}\n{self.summary}"


def display_path(path: Path) -> str:
    """The entry path with the home folder as ``~``."""
    home = Path.home()
    return f"~/{path.relative_to(home)}" if path.is_relative_to(home) else str(path)


class ArtifactRow(Static):
    """Shows the title, kind and version, and below them the entry path the user can open.

    A click opens the entry with the system's default application.
    """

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
    """``auto-approved bash · unattended``, ``auto-denied bash · rule rm -rf *``,
    ``auto-skipped question · unattended · <question>``."""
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


class TranscriptScroll(VerticalScroll):
    """The transcript viewport: anchored to its newest content.

    Textual keeps an anchored widget at the bottom through every layout,
    releases the anchor when the reader scrolls up, and restores it when they
    scroll back to the end. Only rows near the viewport are mounted; the rest
    wait in ``ParkedRows`` spacers (see ``transcript/window.py``).
    """

    def __init__(self, *, id: Optional[str] = None, welcome: Optional[Welcome] = None) -> None:
        super().__init__(id=id)
        self.welcome = welcome
        self._pending: list[Widget] = []
        self._flush_scheduled = False
        self._reconcile_scheduled = False
        self._scroll_reconcile_scheduled = False
        self._park_timer: Optional[Timer] = None

    def compose(self) -> ComposeResult:
        if self.welcome is not None:
            yield self.welcome

    def on_mount(self) -> None:
        self.anchor()

    def on_resize(self) -> None:
        self.schedule_reconcile()

    def watch_scroll_y(self, old_value: float, new_value: float) -> None:
        super().watch_scroll_y(old_value, new_value)
        if round(old_value) != round(new_value) and not self._scroll_reconcile_scheduled:
            # A scroll moves no rows, so the last layout's positions still
            # hold: place rows before the next refresh rather than after it.
            self._scroll_reconcile_scheduled = True
            self.call_later(self._reconcile_scroll)

    def _reconcile_scroll(self) -> None:
        self._scroll_reconcile_scheduled = False
        self.reconcile()

    def following_tail(self) -> bool:
        """The viewport follows the newest row (the reader has not scrolled away)."""
        return self._anchored and not self._anchor_released

    def dismiss_welcome(self) -> None:
        """Remove the start screen; the first transcript row replaces it."""
        if self.welcome is not None:
            self.welcome.remove()
            self.welcome = None

    def show_welcome(self, welcome: Welcome) -> None:
        """Show the start screen again, in an emptied transcript."""
        self.welcome = welcome
        self.mount(welcome)

    def add_row(self, row: Widget) -> None:
        """Append a row. Message rows are placed together once per message-loop pass."""
        self.dismiss_welcome()
        if isinstance(row, DEFERRABLE_ROWS):
            self._pending.append(row)
            if not self._flush_scheduled:
                self._flush_scheduled = True
                self.call_later(self.flush_rows)
            return
        self.flush_rows()
        self.mount(row)

    def flush_rows(self) -> None:
        """Mount the pending rows that reach the viewport; park the older ones."""
        self._flush_scheduled = False
        rows, self._pending = self._pending, []
        if not rows:
            return
        start = tail_start(rows, self._width(), self._band()) if self.following_tail() else len(rows)
        if start:
            self._park_new(rows[:start])
        if start < len(rows):
            self.mount(*rows[start:])
        self.schedule_reconcile()

    def prepend_rows(self, rows: list[Widget]) -> None:
        """Insert older rows above everything; only those that reach the viewport mount."""
        self.dismiss_welcome()
        self.flush_rows()
        if not rows:
            return
        width = self._width()
        children = list(self.children)
        if not children:
            start = tail_start(rows, width, self._band())
            if start:
                self.mount(ParkedRows(rows[:start], (estimated_height(row, width) for row in rows[:start])))
            self.mount(*rows[start:])
        elif isinstance(children[0], ParkedRows):
            children[0].hold(rows, (estimated_height(row, width) for row in rows), front=True)
        else:
            self.mount(ParkedRows(rows, (estimated_height(row, width) for row in rows)), before=0)
        self.schedule_reconcile()

    def clear_rows(self) -> None:
        """Drop every row, mounted, pending or parked."""
        self._pending.clear()
        self.welcome = None
        self.remove_children()

    def schedule_reconcile(self) -> None:
        """Run ``reconcile`` once after the next refresh, however often this is called before it."""
        if not self._reconcile_scheduled:
            self._reconcile_scheduled = True
            self.call_after_refresh(self.reconcile)

    def reconcile(self) -> None:
        """Mount parked rows near the viewport now; park far rows once scrolling rests."""
        self._reconcile_scheduled = False
        height = self.size.height
        if not height or not self.is_mounted:
            return
        top = self.scroll_y
        near_top, near_bottom = top - height * MARGIN_SCREENS, top + height * (1 + MARGIN_SCREENS)
        anchor, anchor_y = self._row_in_view()
        changed = False
        for child in list(self.children):
            if isinstance(child, ParkedRows):
                region = child.virtual_region_with_margin
                if region.y < near_bottom and region.bottom > near_top:
                    changed = self._show_parked(child, region.y, near_top, near_bottom) or changed
        if changed:
            self.call_after_refresh(self._keep_in_place, anchor, anchor_y)
        if self._park_timer is None:
            self._park_timer = self.set_timer(PARK_DELAY_S, self._park_far)
        else:
            self._park_timer.reset()

    def _park_far(self) -> None:
        """Unmount shown rows far from the viewport into the spacers around them.

        Runs ``PARK_DELAY_S`` after scrolling stops, so pruning never delays a
        scroll, and a quick jump away and back finds its rows still mounted.
        """
        self._park_timer = None
        height = self.size.height
        if not height or not self.is_mounted:
            return
        top = self.scroll_y
        far_top, far_bottom = top - height * PARK_SCREENS, top + height * (1 + PARK_SCREENS)
        anchor, anchor_y = self._row_in_view()
        parked: list[Widget] = []
        spacer: Optional[ParkedRows] = None
        for child in list(self.children):
            region = child.virtual_region_with_margin
            if isinstance(child, ParkedRows):
                spacer = child if child.rows else None  # an emptied spacer is on its way out
            elif (
                child is not anchor
                and remount_safe(child)
                # Textual drops unmounted widgets from a selection's text.
                and child not in self.screen.selections
                and (region.bottom <= far_top or region.y >= far_bottom)
            ):
                if spacer is None:
                    spacer = ParkedRows()
                    self.mount(spacer, before=child)
                spacer.hold([child], [region.height])
                parked.append(child)
            else:
                spacer = None
        if parked:
            self.call_after_refresh(self._keep_in_place, anchor, anchor_y)
            # One prune for every parked row: one layout pass, not one per row.
            self.call_later(self._reconcile_after, self.remove_children(parked))

    def _row_in_view(self) -> tuple[Optional[Widget], int]:
        """The first mounted row reaching into the viewport, and its position."""
        top = self.scroll_y
        for child in self.children:
            if not isinstance(child, ParkedRows) and child.virtual_region.bottom > top:
                return child, child.virtual_region.y
        return None, 0

    async def _reconcile_after(self, removal: AwaitRemove) -> None:
        """Look again once parked rows have left the DOM and may mount again."""
        await removal
        self.schedule_reconcile()

    def unpark(self, row: Widget) -> bool:
        """Mount a parked row in its place now, so a late update shows where the row belongs.

        False when no spacer holds ``row``. A restored tool card waits in a
        spacer until first shown; mounting it anywhere else while the spacer
        still held it would leave the spacer waiting for it forever.
        """
        for child in self.children:
            if isinstance(child, ParkedRows) and row in child.rows:
                index = child.rows.index(row)
                self._mount_held(child, index, index + 1)
                self.schedule_reconcile()
                return True
        return False

    def _show_parked(self, spacer: ParkedRows, top: int, near_top: float, near_bottom: float) -> bool:
        span = spacer.span(top, near_top, near_bottom)
        if span is None:
            return False
        start, stop = span
        if not spacer.ready(start, stop):
            return False  # parked moments ago and still leaving; _reconcile_after looks again
        self._mount_held(spacer, start, stop)
        return True

    def _mount_held(self, spacer: ParkedRows, start: int, stop: int) -> None:
        """Mount ``spacer``'s rows ``start:stop`` in its place; the rows above stay held in a new spacer."""
        before, shown, before_heights = spacer.release(start, stop)
        if before:
            self.mount(ParkedRows(before, before_heights), before=spacer)
        self.mount(*shown, before=spacer)
        if not spacer.rows:
            spacer.remove()

    def _keep_in_place(self, anchor: Optional[Widget], anchor_y: int) -> None:
        """Undo the shift that height estimates above the row in view caused."""
        if anchor is None or anchor.parent is not self or self.following_tail():
            return
        delta = anchor.virtual_region.y - anchor_y
        if delta:
            self.scroll_to(y=self.scroll_y + delta, animate=False, immediate=True)

    def _park_new(self, rows: list[Widget]) -> None:
        width = self._width()
        heights = [estimated_height(row, width) for row in rows]
        children = list(self.children)
        if children and isinstance(children[-1], ParkedRows):
            children[-1].hold(rows, heights)
        else:
            self.mount(ParkedRows(rows, heights))

    def _width(self) -> int:
        return self.size.width or FALLBACK_WIDTH

    def _band(self) -> int:
        """Lines from the viewport top to the bottom of its margin below."""
        return (self.size.height or self.app.size.height) * (1 + MARGIN_SCREENS)

    def _wheel_leaves_tail(self, event: events.MouseScrollUp | events.MouseScrollDown) -> bool:
        """A plain wheel tick is the reader leaving the tail, not the stream.

        Pointer scrolling does not release Textual's anchor (keyboard does).
        Worse, a follow animation sets ``scroll_target_y`` at the end before
        ``scroll_y`` arrives. A wheel tick then computes its next target from
        that end, so the page never moves and the next layout snaps back.
        Stop the animation and release before the tick is applied.
        """
        if event.ctrl or event.shift:
            return False
        self.app.animator.force_stop_animation(self, "scroll_y")
        self.app.animator.force_stop_animation(self, "scroll_x")
        if self.is_anchored:
            self.release_anchor()
        return True

    # Textual dispatches a handler from every class in the MRO, so Widget's own
    # wheel handler applies the tick after these. Calling super() scrolled twice.
    def _on_mouse_scroll_down(self, event: events.MouseScrollDown) -> None:
        self._wheel_leaves_tail(event)

    def _on_mouse_scroll_up(self, event: events.MouseScrollUp) -> None:
        self._wheel_leaves_tail(event)

    def anchor(self, anchor: bool = True) -> None:
        """Follow new content with a short scroll instead of an instant jump.

        A reader who already scrolled away owns the viewport. Re-anchoring
        them (a stream paint, a composer layout) is what makes the wheel
        look dead.
        """
        if anchor and self._anchored and self._anchor_released:
            return
        self._anchored = anchor
        if anchor:
            self.scroll_end(animate=True, duration=0.35, easing="out_cubic")

    @property
    def scroll_offset(self) -> Offset:
        """Keep short transcripts top-aligned while anchored.

        While anchored, Textual parks ``scroll_y`` at ``content - viewport``,
        which is negative until the transcript fills the screen and would push
        the first rows down to the composer.
        """
        offset = super().scroll_offset
        return Offset(offset.x, max(0, offset.y))


MARGIN_SCREENS = 1


PARK_SCREENS = 2


PARK_DELAY_S = 0.5


ROW_GAP = 1


UNKNOWN_ROW_HEIGHT = 3


FALLBACK_WIDTH = 80


DEFERRABLE_ROWS = (UserMessage, AssistantMessage, Notice, RunSummary)


def remount_safe(row: Widget) -> bool:
    """A shown row may be unmounted and mounted again without losing state."""
    if isinstance(row, AssistantMessage):
        return not row.streaming
    return isinstance(row, (UserMessage, Notice, RunSummary))


def row_text(row: Widget) -> Optional[tuple[str, int]]:
    """The text a row wraps and the cells its gutter takes, when it is text."""
    if isinstance(row, UserMessage):
        return row.message_text, USER_PROMPT_GUTTER
    if isinstance(row, AssistantMessage):
        return row.message_text, USER_PROMPT_GUTTER
    if isinstance(row, Notice):
        return row.message_text, USER_PROMPT_GUTTER
    if isinstance(row, RunSummary):
        return f"{row.label}\n{row.summary}", USER_PROMPT_GUTTER
    return None


def estimated_height(row: Widget, width: int) -> int:
    """Rows a never-shown row should take at ``width`` cells, gap included."""
    text = row_text(row)
    if text is None:
        return UNKNOWN_ROW_HEIGHT
    body, gutter = text
    columns = max(width - gutter, 1)
    lines = sum(max(1, -(-len(line) // columns)) for line in body.splitlines() or [""])
    return lines + ROW_GAP


def tail_start(rows: Sequence[Widget], width: int, budget: int) -> int:
    """Index of the first row of the shortest tail of ``rows`` that fills ``budget`` lines."""
    start = len(rows)
    used = 0
    while start > 0 and used < budget:
        start -= 1
        used += estimated_height(rows[start], width)
    return start


class ParkedRows(Widget):
    """A blank stand-in, as tall as the unmounted rows it holds, in their place."""

    DEFAULT_CSS = """
    ParkedRows {
        width: 100%;
        height: 0;
    }
    """

    def __init__(self, rows: Iterable[Widget] = (), heights: Iterable[int] = ()) -> None:
        super().__init__(classes="parked-rows")
        self.rows: list[Widget] = []
        self.heights: list[int] = []
        self.hold(rows, heights)

    def render(self) -> str:
        return ""

    def hold(self, rows: Iterable[Widget], heights: Iterable[int], *, front: bool = False) -> None:
        """Take more rows at the end (or the front) and grow to fit them."""
        rows, heights = list(rows), list(heights)
        if front:
            self.rows[:0], self.heights[:0] = rows, heights
        else:
            self.rows.extend(rows)
            self.heights.extend(heights)
        self.styles.height = sum(self.heights)

    def release(self, start: int, stop: int) -> tuple[list[Widget], list[Widget], list[int]]:
        """Hand back rows ``start:stop`` and the rows before them; keep the rows after."""
        before, shown = self.rows[:start], self.rows[start:stop]
        before_heights = self.heights[:start]
        self.rows, self.heights = self.rows[stop:], self.heights[stop:]
        self.styles.height = sum(self.heights)
        return before, shown, before_heights

    def span(self, top: int, near_top: float, near_bottom: float) -> Optional[tuple[int, int]]:
        """Indexes of held rows inside ``near_top..near_bottom`` when this spacer starts at ``top``."""
        first: Optional[int] = None
        stop = 0
        y = top
        for index, height in enumerate(self.heights):
            if y + height > near_top and y < near_bottom:
                if first is None:
                    first = index
                stop = index + 1
            y += height
        return None if first is None else (first, stop)

    def ready(self, start: int, stop: int) -> bool:
        """Every row in ``start:stop`` has finished leaving the DOM and can mount."""
        return all(row.parent is None for row in self.rows[start:stop])


_MERMAID_FENCE = re.compile(r"```mermaid\s*\n(.*?)```", re.DOTALL | re.IGNORECASE)


class DeferredMarkdown:
    """Assistant markdown (and mermaid diagrams), parsed when first rendered.

    Restored and parked rows that are never scrolled into view never parse.
    """

    def __init__(self, source: str) -> None:
        self.source = source
        self._built: Group | None = None

    def build(self) -> Group:
        """The parsed markdown and drawn diagrams; parsed on the first call, then reused."""
        if self._built is None:
            prose, diagrams = render_mermaid(self.source)
            self._built = Group(themed_markdown(prose), *diagrams)
        return self._built

    def __rich_console__(self, console: Console, options: ConsoleOptions) -> RenderResult:
        yield self.build()


def render_mermaid(content: str) -> tuple[str, tuple[Text, ...]]:
    """Replace ```mermaid fences with termaid diagrams. The rest stays markdown.

    termaid ships in the optional ``symphony-code[diagrams]`` extra; without it
    each fence stays in the markdown and shows as a plain code block.
    """
    diagrams: list[Text] = []

    def draw(match: re.Match[str]) -> str:
        source = match.group(1).strip()
        if not source:
            return match.group(0)
        try:
            from termaid import render_rich
        except ImportError:
            return match.group(0)
        try:
            diagrams.append(render_rich(source))
        except Exception as exc:  # noqa: BLE001
            diagrams.append(Text(f"Could not render diagram ({exc}).", style="#c67b82"))
        return ""

    return _MERMAID_FENCE.sub(draw, content).strip() or " ", tuple(diagrams)


class ArtifactsScreen(ModalBase[None]):
    """List the latest versions of the session's artifacts."""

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
