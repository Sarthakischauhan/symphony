"""Richer tool views: image attachments, highlighted code, grouped call snapshots and the call-detail drawer."""
from __future__ import annotations

from dataclasses import dataclass
from dataclasses import field
from pathlib import Path
from typing import Any, Mapping, Sequence
from typing import TYPE_CHECKING
import re

from rich.console import Group
from rich.style import Style
from rich.text import Text
from textual import events
from textual.binding import Binding
from textual.containers import Container
from textual.containers import Horizontal
from textual.content import Content
from textual.widgets import Input, Static

from coding_agent.tui.screens.modal import ModalBase, ModalCloseButton, ModalScroll
from coding_agent.tui.theme import CONTENT_MODAL_CSS
from coding_agent.tui.theme import textual_color
from coding_agent.tui.tools import CallTally, CountedCall, is_exploring, colour, note
from coding_agent.tui.tools import ToolCallRecord
from coding_agent.tui.tools import choose_completion_verb, explored_count_label, parse_activity
from coding_agent.tui.tools import header_target, patch_path, tool_detail, tool_label
from coding_agent.tui.transcript import SelectableStatic
from coding_agent.tui.transcript import clip_text, return_composer_focus
from collections import deque
from difflib import SequenceMatcher
from time import monotonic
from typing import Callable, Final
from textual.message import Message
from textual.widgets import Collapsible
from coding_agent.tools.summary import ToolSummary
from coding_agent.tui.tools import strip_activity_json, take_activity
from coding_agent.tui.images import ImageAttachment, ImageModal
from coding_agent.tui.tools import generate_image_result, read_file_detail, read_file_result, result_preview, tool_header_text
from coding_agent.tui.tools import string_field
from coding_agent.tui.tools import arguments_view, code_view, diff_view, lexer_for_path, split_diff_view, strip_line_numbers

if TYPE_CHECKING:
    from core_ai.types import Content

    from coding_agent.tools.bash import Stream



















































LIVE_STATUSES = frozenset({"preparing", "running"})


SHIMMER_COLORS = ("#6f5930", "#94733a", "#bd9145", "#e2b85f", "#f0d58a", "#d7a84b", "#a77f3d")


SHIMMER_SECONDS = 0.12


ROW_META = "tool_row"


@dataclass(frozen=True)
class ThoughtSnapshot:
    """Display data retained after a completed reasoning widget is folded."""

    title: str
    content: str = ""


@dataclass(frozen=True)
class ToolCallSnapshot:
    """Display data retained after a live tool card is folded away."""

    call_id: str
    tool_name: str = "tool"
    label: str = "Tool"
    detail: str = ""
    status: str = "done"
    result: str = ""
    activity_verb: str = ""
    activity_reason: str = ""
    activity_group: str = ""
    duration: float | None = None
    # The file a read or edit touched, so fold headers count distinct files.
    path: str = ""
    # What reopens a finished call's details from its row. Not part of equality.
    record: ToolCallRecord | None = field(default=None, compare=False, repr=False)

    def counted(self) -> CountedCall:
        return CountedCall(
            self.tool_name,
            path=self.path,
            running=self.status in LIVE_STATUSES,
            failed=self.status == "failed",
        )

    def as_text(self) -> str:
        marker = "×" if self.status == "failed" else "✓"
        line = f"{marker}  {self.label}"
        if self.detail:
            line = f"{line}  {self.detail}"
        if self.result:
            line = f"{line}\n   {self.result}"
        return line


def snapshot_from_call(
    *,
    call_id: str,
    tool_name: str,
    arguments: Mapping[str, Any] | None = None,
    raw_arguments: str = "",
    status: str = "done",
    result: str = "",
    activity: Mapping[str, Any] | None = None,
) -> ToolCallSnapshot:
    label, _icon = tool_label(tool_name)
    display_arguments = dict(arguments or {})
    nested_activity = display_arguments.pop("activity", None)
    parsed = parse_activity(activity if isinstance(activity, Mapping) else nested_activity)
    detail = tool_detail(tool_name, display_arguments, raw_arguments)
    if tool_name == "patch" and not detail:
        detail = patch_path(display_arguments, raw_arguments, result)
    record = ToolCallRecord(
        call_id=call_id,
        tool_name=tool_name,
        arguments=display_arguments,
        raw_arguments=raw_arguments,
        result=result,
        status=status,
    )
    return ToolCallSnapshot(
        call_id=call_id,
        tool_name=tool_name,
        label=label,
        detail=clip_text(detail, 300),
        status=status,
        result=clip_text(result, 260) if result else "",
        activity_verb=parsed.verb,
        activity_reason=parsed.reason,
        activity_group=parsed.group,
        duration=None,
        path=str(display_arguments.get("path") or ""),
        record=record if status not in LIVE_STATUSES else None,
    )


NESTED_GUIDE = "tool-call-summary--guide"


NESTED_VERB = "tool-call-summary--verb"


NESTED_ARGS = "tool-call-summary--args"


NESTED_DETAIL = "tool-call-summary--detail"


NESTED_VERB_FAILED = "tool-call-summary--verb-failed"


NESTED_VERB_RUNNING = "tool-call-summary--verb-running"


GUIDE_BRANCH = "├"


GUIDE_LAST = "└"


GUIDE_CONTINUE = "│"


GUIDE_END = " "


UNMOUNTED_NESTED_STYLE = Style()


NESTED_WEIGHT = Style(bold=False)


HOVER_STYLE = Style(bgcolor="#262626")


def verb_component(status: str) -> str:
    """Return the verb's component class: danger when failed, warning while live."""
    if status == "failed":
        return NESTED_VERB_FAILED
    if status in LIVE_STATUSES:
        return NESTED_VERB_RUNNING
    return NESTED_VERB


def detail_preview(content: str, limit: int) -> str:
    """A thought's markdown as one clipped line of plain text, markers stripped."""
    from coding_agent.tui.thinking import thinking_plain_text

    return clip_text(thinking_plain_text(content), limit)


def guide_glyphs(is_last: bool) -> tuple[str, str]:
    """Return the guide for a row's first line and for its continuation."""
    if is_last:
        return GUIDE_LAST, GUIDE_END
    return GUIDE_BRANCH, GUIDE_CONTINUE


def append_nested_row(
    text: Text,
    styles: Mapping[str, Style],
    guide: str,
    status: str,
    verb: str,
    args: str,
    *,
    row: Style | None = None,
) -> None:
    """Append one row: guide, verb (coloured by status), then arguments.

    ``row`` is layered over the verb and arguments: the click target and the
    hover highlight of a row that opens its call's details.
    """
    row = row or Style()
    text.append("\n")
    text.append(guide, style=styles[NESTED_GUIDE])
    text.append(" ", style=row)
    text.append(verb, style=styles[verb_component(status)] + row)
    if args:
        text.append(f" {args}", style=styles[NESTED_ARGS] + row)


def append_continuation(text: Text, styles: Mapping[str, Style], guide: str, content: str) -> None:
    """Append a row's second line under the guide's continuation glyph."""
    text.append("\n")
    text.append(guide, style=styles[NESTED_GUIDE])
    text.append(f" {detail_preview(content, 220)}", style=styles[NESTED_DETAIL])


class ToolCallSummary(SelectableStatic, can_focus=True):
    """One stretch of tool calls that share an activity, grouped at render time.

    The live transcript mounts a group once and updates its rows in place:
    ``update_call`` swaps a call's snapshot, so running → done is a text
    change. A live group starts expanded; ``close`` folds it when the stretch
    ends unless the reader opened it themselves.

    Expanded rows start at the header's left edge behind an fx-style tree
    guide, one line each: guide, verb, then arguments. A running command adds
    its last output lines under its row. The ``tool-call-summary--*``
    component classes in theme.toml colour each part.

    A finished row is a click target: it opens that call's details (an
    Update's diff, a command and its output) from the row's record. A click
    anywhere else, or Enter, folds or unfolds the group.
    """

    COMPONENT_CLASSES = {
        NESTED_GUIDE,
        NESTED_VERB,
        NESTED_ARGS,
        NESTED_DETAIL,
        NESTED_VERB_FAILED,
        NESTED_VERB_RUNNING,
    }

    def __init__(
        self,
        calls: Sequence[ToolCallSnapshot | ThoughtSnapshot] | None = None,
        *,
        expanded: bool = False,
    ) -> None:
        self.calls: list[ToolCallSnapshot] = []
        self.entries: list[ToolCallSnapshot | ThoughtSnapshot] = []
        self.is_expanded = expanded
        # Set when the reader toggles the group; ``close`` never folds it then.
        self.user_expanded = False
        # Entry index of the clickable row under the pointer.
        self._hover: int | None = None
        # Animates the heading while a member runs; stopped once none does.
        self._shimmer_step = 0
        self._shimmer_timer = None
        self._tally = CallTally()
        self._thoughts = 0
        super().__init__(classes="tool-call-summary", markup=False)
        # Restored/completed runs can contain thousands of entries. Build once
        # rather than rescanning the growing group for every snapshot.
        seen: set[str] = set()
        for call in calls or ():
            if isinstance(call, ThoughtSnapshot):
                self.entries.append(call)
                self._thoughts += 1
            elif call.call_id not in seen:
                seen.add(call.call_id)
                self.calls.append(call)
                self.entries.append(call)
                self._tally.add(call.counted())
        self.title = self._summary_title()
        self.set_class(self._tally.failed > 0, "has-failures")

    def heading(self) -> tuple[str, str]:
        """(verb, reason) the header leads with: the model's own words for its latest step.

        The rows under the header already show each call, so the header says
        why, not what: "Searching · Find the rendering path". Calls the model
        did not label fall back to counting the work: "Read 3 files".
        """
        for call in reversed(self.calls):
            if call.activity_verb or call.activity_reason:
                return call.activity_verb, call.activity_reason
        return (
            self._tally.label()
            or explored_count_label(tool_count=0, thought_count=self._thoughts)
        ), ""

    def _refresh_rows(self, *, layout: bool) -> None:
        if not self.is_mounted:
            return
        if layout:
            self.refresh(layout=True)
        else:
            self._invalidate_render_cache(layout=False)

    @property
    def running(self) -> bool:
        return self._tally.running > 0

    def _summary_title(self) -> str:
        verb, reason = self.heading()
        title = " · ".join(part for part in (verb, reason) if part)
        failed = self._tally.failed
        return f"{title} · {failed} failed" if failed else title

    def _note_added(self, snapshot: ToolCallSnapshot) -> None:
        self._tally.add(snapshot.counted())

    def _note_removed(self, snapshot: ToolCallSnapshot) -> None:
        self._tally.remove(snapshot.counted())

    def _mark_failures(self) -> None:
        failed = self._tally.failed > 0
        if self.has_class("has-failures") != failed:
            self.set_class(failed, "has-failures")

    def accepts(self, snapshot: ToolCallSnapshot) -> bool:
        """A group folds a run of exploring calls, whatever activity the model gave them."""
        return is_exploring(snapshot.tool_name) and all(is_exploring(call.tool_name) for call in self.calls)

    def render(self) -> Text:
        verb, reason = self.heading()
        failed = sum(call.status == "failed" for call in self.calls)
        text = Text()
        verb = clip_text(verb, 60)
        if self.running:
            for index, character in enumerate(verb):
                color = SHIMMER_COLORS[(index + self._shimmer_step) % len(SHIMMER_COLORS)]
                text.append(character, style=f"bold {color}")
        else:
            text.append(verb, style="bold #8ab4cf")
        if reason:
            text.append(" · " if verb else "", style="#a2adb8")
            text.append(clip_text(reason, 120), style="#a2adb8")
        if failed:
            text.append(f" · {failed} failed", style="bold #d66b73")
        if not self.is_expanded:
            thought = next(
                (entry for entry in self.entries if isinstance(entry, ThoughtSnapshot)),
                None,
            )
            if thought is not None and thought.content:
                self._append_detail(text, thought.content, 96)
            return text
        self._append_nested_rows(text)
        return text

    def _nested_style(self, component: str) -> Style:
        themed = self.get_component_rich_style(
            component, partial=True, default=UNMOUNTED_NESTED_STYLE
        )
        return themed + NESTED_WEIGHT

    def _append_detail(self, text: Text, content: str, limit: int) -> None:
        text.append(f"\n{detail_preview(content, limit)}", style=self._nested_style(NESTED_DETAIL))

    def _append_nested_rows(self, text: Text) -> None:
        """One compact line per entry behind the guide, flush with the header."""
        styles = {component: self._nested_style(component) for component in self.COMPONENT_CLASSES}
        last_index = len(self.entries) - 1
        from coding_agent.tui.thinking import thinking_plain_text

        for index, entry in enumerate(self.entries):
            guide, continuation = guide_glyphs(index == last_index)
            if isinstance(entry, ThoughtSnapshot):
                title = thinking_plain_text(entry.title)
                append_nested_row(text, styles, guide, "done", title, "")
                if entry.content:
                    append_continuation(text, styles, continuation, entry.content)
                continue
            opens = entry.record is not None
            row = Style(meta={ROW_META: index}) if opens else None
            if opens and index == self._hover:
                row = (row or Style()) + HOVER_STYLE
            append_nested_row(
                text, styles, guide, entry.status, entry.label, header_target(entry.detail), row=row
            )

    @property
    def call_ids(self) -> list[str]:
        return [call.call_id for call in self.calls]

    @property
    def count(self) -> int:
        return len(self.calls)

    def add_call(self, snapshot: ToolCallSnapshot, *, layout: bool = True) -> None:
        if snapshot.call_id not in self.call_ids:
            self.calls.append(snapshot)
            self.entries.append(snapshot)
            self._note_added(snapshot)
        self.title = self._summary_title()
        self._mark_failures()
        self._sync_shimmer()
        self._refresh_rows(layout=layout)

    def update_call(self, snapshot: ToolCallSnapshot) -> None:
        """Swap in a call's newer snapshot; a status change only re-renders text."""
        index = self.call_ids.index(snapshot.call_id)
        previous = self.calls[index]
        self.calls[index] = snapshot
        self.entries[self.entries.index(previous)] = snapshot
        self._note_removed(previous)
        self._note_added(snapshot)
        self.title = self._summary_title()
        self._mark_failures()
        self._sync_shimmer()
        # A collapsed group is one cropped line, so a status change only
        # repaints. An open group keeps the layout it had, because a row can
        # wrap onto another line.
        self._refresh_rows(layout=self.is_expanded)

    def on_mount(self) -> None:
        self._sync_shimmer()

    def _sync_shimmer(self) -> None:
        """Run the heading's shimmer exactly while a member is running."""
        if not self.is_mounted:
            return
        if self.running and self._shimmer_timer is None:
            self._shimmer_timer = self.set_interval(SHIMMER_SECONDS, self._advance_shimmer)
        elif not self.running and self._shimmer_timer is not None:
            self._shimmer_timer.stop()
            self._shimmer_timer = None

    def _advance_shimmer(self) -> None:
        self._shimmer_step = (self._shimmer_step + 1) % len(SHIMMER_COLORS)
        self.refresh()

    def remove_call(self, call_id: str) -> None:
        index = self.call_ids.index(call_id)
        removed = self.calls.pop(index)
        self.entries.remove(removed)
        self._note_removed(removed)
        self.title = self._summary_title()
        self._mark_failures()
        self.refresh(layout=True)

    def add_thought(
        self,
        title: str,
        content: str = "",
        *,
        layout: bool = True,
    ) -> None:
        self.entries.append(ThoughtSnapshot(title=title, content=content))
        self._thoughts += 1
        self.title = self._summary_title()
        if layout:
            self.refresh(layout=True)

    def toggle(self) -> None:
        """The reader's expand/collapse; a group they opened stays open."""
        self.is_expanded = not self.is_expanded
        self.user_expanded = self.is_expanded
        self.refresh(layout=True)

    def close(self) -> None:
        """Fold a finished live stretch unless the reader opened it."""
        if self.is_expanded and not self.user_expanded:
            self.is_expanded = False
            self.refresh(layout=True)

    def on_click(self, event: events.Click) -> None:
        event.stop()
        index = event.style.meta.get(ROW_META)
        if isinstance(index, int) and self.open_call(index):
            return
        self.toggle()
        self.app.call_after_refresh(return_composer_focus, self)

    def open_call(self, index: int) -> bool:
        """Open the details of the finished call drawn at entry ``index``."""
        from coding_agent.tui.tool_views import ToolCallModal

        if not 0 <= index < len(self.entries):
            return False
        entry = self.entries[index]
        if not isinstance(entry, ToolCallSnapshot) or entry.record is None:
            return False
        self.app.push_screen(ToolCallModal(entry.record.widget()))
        return True

    def on_mouse_move(self, event: events.MouseMove) -> None:
        index = event.style.meta.get(ROW_META)
        hover = index if isinstance(index, int) else None
        if hover != self._hover:
            self._hover = hover
            self.refresh()

    def on_leave(self, event: events.Leave) -> None:
        if self._hover is not None:
            self._hover = None
            self.refresh()

    def on_key(self, event: events.Key) -> None:
        if event.key in {"enter", "space"}:
            event.stop()
            event.prevent_default()
            self.toggle()

    def snapshot_text(self) -> str:
        return "\n\n".join(call.as_text() for call in self.calls)

    def archive_text(self) -> str:
        """Keep archived/explore transcripts as compact tool names only."""
        return "\n".join(
            entry.title if isinstance(entry, ThoughtSnapshot) else entry.label
            for entry in self.entries
        )


class CompletedRunSummary(ToolCallSummary):
    """A folded collection covering the work that happened before the final reply."""

    def __init__(
        self,
        calls: Sequence[ToolCallSnapshot] | None = None,
        *,
        verb: str = "",
        duration: str = "",
        detail: str = "",
    ) -> None:
        self._verb = verb.strip() or choose_completion_verb()
        self._duration = duration
        self._detail = detail
        super().__init__(calls)

    def _summary_title(self) -> str:
        timing = f" for {self._duration}" if self._duration else ""
        detail = f" · {self._detail}" if self._detail else ""
        return f"{self._verb}{timing}{detail}"

    def render(self) -> Text:
        text = Text()
        text.append(self._verb, style="bold #8ab4cf")
        if self._duration:
            text.append(f" for {self._duration}", style="#a2adb8")
        if self._detail:
            text.append(f" · {self._detail}", style="#a2adb8")
        if self.is_expanded:
            self._append_nested_rows(text)
        return text


_FILE_TOKEN = re.compile(r"(?<!\S)([A-Za-z0-9_./-]+\.[A-Za-z0-9]+)(?!\S)")


_CODE_SUFFIXES = {".py", ".js", ".ts", ".json", ".md", ".toml", ".yaml", ".yml", ".sh"}


TAB_META = "detail_view"


class DetailTabs(Static):
    """The drawer's view names. A click on one opens it.

    Clicks are read from a plain style key rather than an ``@click`` action,
    so Textual does not restyle the names as links.
    """

    def on_click(self, event: events.Click) -> None:
        index = event.style.meta.get(TAB_META)
        if isinstance(index, int) and isinstance(self.screen, ToolCallModal):
            event.stop()
            self.screen.action_show_view(index)


class ToolCallModal(ModalBase[None]):
    """A drawer with one finished tool call, opened from its transcript row.

    It docks to the right at full height, so the transcript stays in view.
    The header carries a status badge, the tool and its target, the request
    and its facts. Below it the call's views (Diff, Split, Output, Arguments,
    ...) switch with 1-9, Tab, or a click on their name.

    The drawer is rendered once when it opens. Live calls stay in the
    transcript and do not push updates into it, so a busy run cannot stall the
    UI by rebuilding it on every chunk.
    """

    BINDINGS = [
        ("slash", "focus_search", "Search"),
        ("w", "toggle_wrap", "Wrap"),
        ("y", "copy_detail", "Copy"),
        Binding("tab", "cycle_view(1)", "Next view", show=False, priority=True),
        Binding("shift+tab", "cycle_view(-1)", "Previous view", show=False, priority=True),
        *[Binding(str(number), f"show_view({number - 1})", show=False) for number in range(1, 10)],
    ]

    # Layout only. Colours come from the active theme in ``restyle``.
    CSS = CONTENT_MODAL_CSS + """
    ToolCallModal { align: right top; background: rgba(0, 0, 0, 0.45); }
    ToolCallModal #content-pane {
        width: 76%;
        max-width: 160;
        height: 100%;
        padding: 0;
        border: none;
    }
    #detail-head { width: 100%; height: auto; padding: 1 2 0 2; background: transparent; }
    ToolCallModal #content-title { width: 1fr; height: auto; padding: 0; background: transparent; }
    ToolCallModal #modal-close { dock: none; width: auto; margin-left: 2; background: transparent; }
    /* What was asked: the command, the path or the query. */
    #tool-command { width: 100%; height: auto; padding: 1 2 0 2; background: transparent; }
    #tool-meta { width: 100%; height: auto; padding: 1 2 0 2; background: transparent; }
    #tool-jumps { height: 1; margin: 1 2 0 2; }
    .jump-chip { width: auto; height: 1; margin-right: 2; }
    #detail-tabs { width: 100%; height: 2; margin-top: 1; padding: 0 2; background: transparent; }
    #tool-search { display: none; width: 100%; height: 1; margin: 1 2 0 2; }
    ToolCallModal #content-body { padding: 1 2 1 2; background: transparent; }
    #tool-detail { width: 100%; height: auto; background: transparent; }
    ToolCallModal .modal-footer { height: 2; padding: 1 2 0 2; background: transparent; }
    """

    def __init__(self, tool: ToolCallWidget) -> None:
        super().__init__()
        self.tool = tool
        self._wrap = False
        self._views = tool.detail_views()
        self._view = 0

    def compose(self):  # type: ignore[no-untyped-def]
        status = "failed" if self.tool.status == "failed" else "done"
        with Container(id="content-pane", classes=f"modal-pane status-{status}"):
            with Horizontal(id="detail-head"):
                yield Static(self._title(), id="content-title", markup=False)
                yield ModalCloseButton("Esc", id="modal-close")
            request = self.tool.detail_request()
            if request is not None:
                yield Static(request, id="tool-command", markup=False)
            facts = self._facts()
            if facts.plain:
                yield Static(facts, id="tool-meta", markup=False)
            chips = self._jump_targets()
            if chips:
                with Horizontal(id="tool-jumps"):
                    for path in chips:
                        yield Static(path, classes="jump-chip", markup=False)
            yield DetailTabs(self._tabs(), id="detail-tabs", markup=False)
            yield Input(placeholder="Search", id="tool-search")
            with ModalScroll(id="content-body", classes="modal-body"):
                yield SelectableStatic(self._body(), id="tool-detail", markup=False)
            yield Static(self._footer(), classes="modal-footer", markup=False)

    def on_mount(self) -> None:
        self._paint()
        self.query_one(ModalScroll).focus()

    def restyle(self) -> None:
        """Repaint in the theme now in effect, after the app switches themes."""
        self._paint()
        self.query_one("#content-title", Static).update(self._title())
        request = self.tool.detail_request()
        for widget in self.query("#tool-command"):
            if isinstance(widget, Static) and request is not None:
                widget.update(request)
        for widget in self.query("#tool-meta"):
            if isinstance(widget, Static):
                widget.update(self._facts())
        self.query_one("#detail-tabs", Static).update(self._tabs())
        self.query_one(".modal-footer", Static).update(self._footer())
        self.query_one("#tool-detail", Static).update(self._body())

    def _paint(self) -> None:
        """The pane's colours from the palette: its background matches the
        code views', and its left edge is the status colour."""
        failed = self.tool.status == "failed"
        pane = self.query_one("#content-pane")
        pane.styles.background = textual_color(colour("background"))
        pane.styles.border_left = ("outer", textual_color(colour("keyword" if failed else "string")))
        edge = textual_color(colour("edge"))
        self.query_one("#detail-tabs").styles.border_bottom = ("solid", edge)
        self.query_one(".modal-footer").styles.border_top = ("solid", edge)
        for widget in self.query("#tool-command"):
            widget.styles.color = textual_color(colour("subtext"))
        for widget in self.query(".jump-chip"):
            widget.styles.color = textual_color(colour("tag"))

    def on_input_changed(self, event: Input.Changed) -> None:
        if event.input.id != "tool-search":
            return
        query = event.value.strip().lower()
        body = self.query_one("#tool-detail", Static)
        if not query:
            body.update(self._body())
            return
        lines = self.tool.detail_plain().splitlines()
        matches = [line for line in lines if query in line.lower()]
        body.update(Text("\n".join(matches), style=colour("foreground")) if matches else note("No matches."))

    def action_focus_search(self) -> None:
        search = self.query_one("#tool-search", Input)
        search.display = True
        search.focus()

    def action_toggle_wrap(self) -> None:
        self._wrap = not self._wrap
        self.query_one("#tool-detail", Static).update(self._body())

    def action_copy_detail(self) -> None:
        self.app.copy_to_clipboard(self.tool.detail_plain())
        self.app.notify("Copied tool details.")

    def action_show_view(self, index: int) -> None:
        if not 0 <= index < len(self._views) or index == self._view:
            return
        self._view = index
        self.query_one("#detail-tabs", Static).update(self._tabs())
        self.query_one("#tool-detail", Static).update(self._body())
        self.query_one(ModalScroll).scroll_home(animate=False)

    def action_cycle_view(self, step: int) -> None:
        self.action_show_view((self._view + step) % len(self._views))

    @property
    def view_name(self) -> str:
        return self._views[self._view][0]

    def _body(self) -> object:
        _name, rows = self._views[self._view]
        return Group(*(rows(self._wrap) or [note("No details yet.")]))

    def _title(self) -> Content:
        """A status badge, then the tool and its target."""
        failed = self.tool.status == "failed"
        tint = textual_color(colour("keyword" if failed else "string"))
        badge = (" FAILED " if failed else " DONE ", f"bold {textual_color(colour('background'))} on {tint}")
        return Content.assemble(badge, "  ", self.tool.detail_title())

    def _facts(self) -> Text:
        text = Text()
        for index, (fact, tint) in enumerate(self.tool.detail_facts()):
            if index:
                text.append("   ")
            text.append(fact, style=tint)
        return text

    def _tabs(self) -> Text:
        """The views as tabs: the open one lit, each with its number key; a click opens it."""
        text = Text()
        for index, (name, _rows) in enumerate(self._views):
            click = Style(meta={TAB_META: index})
            if index:
                text.append("  ")
            if index == self._view:
                lit = Style(color=colour("background"), bgcolor=colour("foreground"), bold=True)
                text.append(f" {index + 1} {name} ", style=lit + click)
            else:
                text.append(f" {index + 1} ", style=Style(color=colour("muted")) + click)
                text.append(f"{name} ", style=Style(color=colour("subtext")) + click)
        return text

    @staticmethod
    def _footer() -> Text:
        """Key hints as keycaps."""
        text = Text()
        for index, (key, action) in enumerate(
            (("Tab", "view"), ("↑↓", "scroll"), ("/", "search"), ("w", "wrap"), ("y", "copy"), ("Esc", "close"))
        ):
            if index:
                text.append("   ")
            text.append(f" {key} ", style=Style(color=colour("foreground"), bgcolor=colour("overlay"), bold=True))
            text.append(f" {action}", style=colour("muted"))
        return text

    def _jump_targets(self) -> tuple[str, ...]:
        workspace = self.tool.workspace
        if workspace is None:
            return ()
        candidates = [str(self.tool.arguments.get("path") or "")]
        candidates.extend(_FILE_TOKEN.findall(self.tool._summary()))
        found: list[str] = []
        root = workspace.resolve()
        for candidate in candidates:
            path = Path(candidate)
            if path.suffix.lower() not in _CODE_SUFFIXES or path.is_absolute():
                continue
            if (root / path).is_file() and candidate not in found:
                found.append(candidate)
            if len(found) == 4:
                break
        return tuple(found)


IMAGE_CHIP = "[Image 1]"


LIVE_OUTPUT_TAIL_LINES: Final = 6


LIVE_OUTPUT_LINE_CHARS: Final = 4096


class BashToolHeader(Horizontal, can_focus=True):
    """Focusable card header. A click or Enter opens the card in place; a
    double-click or ``o`` opens its full details."""

    class Toggle(Message):
        def __init__(self, *, full: bool = False, undo_first_click: bool = False) -> None:
            self.full = full
            # A double-click's first click already toggled the card in place.
            self.undo_first_click = undo_first_click
            super().__init__()

    def _on_click(self, event: events.Click) -> None:
        event.stop()
        double = event.chain >= 2
        self.post_message(self.Toggle(full=double, undo_first_click=double))
        self.app.call_after_refresh(return_composer_focus, self)

    def _on_key(self, event: events.Key) -> None:
        if event.key in {"enter", "space"}:
            event.stop()
            self.post_message(self.Toggle())
        elif event.key == "o":
            event.stop()
            self.post_message(self.Toggle(full=True))


@dataclass(frozen=True)
class ToolOutcome:
    """Completion fields from a protocol-3 ``tool_execution_completed`` payload."""

    status: str
    duration_ms: int | None = None
    exit_code: int | None = None
    summary: ToolSummary | None = None

    @classmethod
    def from_payload(cls, payload: Mapping[str, Any]) -> "ToolOutcome | None":
        """Read the typed fields; ``None`` when the event predates them."""
        status = payload.get("status")
        if not isinstance(status, str):
            return None
        duration = payload.get("duration_ms")
        exit_code = payload.get("exit_code")
        raw = payload.get("summary")
        summary: ToolSummary | None = None
        if isinstance(raw, Mapping):
            summary = ToolSummary(
                lines=_count(raw.get("lines")),
                matches=_count(raw.get("matches")),
                added=_count(raw.get("added")),
                removed=_count(raw.get("removed")),
                start_line=_count(raw.get("start_line")),
            )
        return cls(
            status=status,
            duration_ms=int(duration) if isinstance(duration, (int, float)) else None,
            exit_code=exit_code if isinstance(exit_code, int) else None,
            summary=summary,
        )

    @property
    def failed(self) -> bool:
        return self.status in {"error", "cancelled", "timeout"}


def _count(value: Any) -> int | None:
    return value if isinstance(value, int) else None


class ToolCallWidget(Collapsible):
    """A collapsible tool lifecycle card that updates as arguments/results arrive."""

    # Exploring calls (reads, searches) fold into a counted group row; every
    # other call keeps a one-line card of its own that expands in place. See
    # ``kinds`` for the rule.
    @property
    def keep_in_transcript(self) -> bool:
        return not is_exploring(self.tool_name)

    # Set by cards that resolve paths against the workspace (generate_image).
    workspace: Path | None = None

    def __init__(self, call_id: str, tool_name: str) -> None:
        self._body = self._make_body()
        self._tool_label = Static(classes="tool-call-label", markup=False)
        self.call_id = call_id
        self.tool_name = tool_name
        self.arguments: dict[str, Any] = {}
        self.raw_arguments = ""
        self.result = ""
        self.status = "preparing"
        self._started_at = monotonic()
        self._duration: float | None = None
        self.exit_code: int | None = None
        self.summary: ToolSummary | None = None
        self.activity_verb = ""
        self.activity_reason = ""
        self.activity_group = ""
        self._body_dirty = True
        self._header_values: tuple[str, str, str] | None = None
        # Cells in the painted header. The line crops, so length changes paint
        # in place; a status-only recolor does not relayout either.
        self._header_cells = -1
        self._styled_status: str | None = None
        super().__init__(
            title=tool_label(tool_name)[0],
            collapsed=True,
            collapsed_symbol="",
            expanded_symbol="",
            classes="tool-call",
        )
        self.refresh_content()

    def _make_body(self) -> Static:
        return SelectableStatic(markup=False)

    def compose(self):  # type: ignore[no-untyped-def]
        # The visible header is the timeline line. CollapsibleTitle is zero
        # height and would still rewrite its label on mount, and each rewrite
        # asks the screen to lay out. It stays unmounted.
        with BashToolHeader(classes="tool-call-header"):
            yield self._tool_label
        with self.Contents():
            yield self._body

    def on_bash_tool_header_toggle(self, event: BashToolHeader.Toggle) -> None:
        event.stop()
        if self.status in LIVE_STATUSES:
            return
        if event.undo_first_click:
            self.collapsed = not self.collapsed
        if event.full:
            self.open_detail()
            return
        self.collapsed = not self.collapsed

    def open_detail(self) -> None:
        """Open a finished call in a card. Live calls stay in the transcript."""
        if self.status in LIVE_STATUSES:
            return
        self.app.push_screen(ToolCallModal(self))

    def detail_title(self) -> Content:
        label, target, status = self._header_values or (self._tool_title()[0], "", self.status)
        return tool_header_text(label, target, status)

    def detail_views(self) -> list[tuple[str, Callable[[bool], list[Any]]]]:
        """The details drawer's views, first one shown: (name, rows for a wrap setting)."""
        return [("Result", self._wrapped(self.detail_rows)), ("Arguments", self._argument_rows)]

    @staticmethod
    def _wrapped(rows: Callable[..., list[Any]]) -> Callable[[bool], list[Any]]:
        return lambda wrap: rows(wrap=wrap)

    def _argument_rows(self, wrap: bool) -> list[Any]:
        return [arguments_view(dict(self.arguments), self.raw_arguments, wrap=wrap)]

    def detail_facts(self) -> list[tuple[str, str]]:
        """Short (text, colour) facts the details drawer shows under its title.

        The status itself is the drawer's badge, so it is not repeated here.
        """
        facts: list[tuple[str, str]] = []
        if self.exit_code not in (None, 0):
            facts.append((f"exit {self.exit_code}", colour("keyword")))
        if self._duration is not None:
            facts.append((f"{self._duration:.1f}s", colour("muted")))
        timeout = self.arguments.get("timeout")
        if timeout:
            facts.append((f"timeout {timeout}s", colour("muted")))
        return facts

    def detail_request(self) -> Text | None:
        """What was asked, shown once above the result: a path, a query, a command."""
        request = self._summary()
        return Text(request, style=colour("foreground")) if request else None

    def detail_rows(self, *, wrap: bool = False) -> list[Any]:
        """The result only; the request is shown once above it."""
        if not self.result:
            return [Text("No result.", style=colour("muted"))]
        return [code_view(self.result, lexer="text", wrap=wrap)]

    def detail_plain(self) -> str:
        """Plain command/path and result for the card's copy binding."""
        return "\n\n".join(part for part in (self._summary(), self.result) if part)

    def _watch_collapsed(self, collapsed: bool) -> None:
        # Collapsible scrolls itself into view after every state change. The
        # transcript already owns tail-following, so that competing scroll
        # produces visible jumps as tools complete.
        self._update_collapsed(collapsed)
        if collapsed:
            self.post_message(self.Collapsed(self))
        else:
            self.post_message(self.Expanded(self))
        self._body.display = not collapsed
        self.refresh_content()

    def set_arguments(self, arguments: Mapping[str, Any] | None, raw: str = "") -> None:
        incoming = dict(arguments or {})
        if incoming:
            self.arguments = incoming
        elif raw:
            self.arguments = {}
        self._apply_activity(take_activity(self.arguments))
        if raw:
            self.raw_arguments = strip_activity_json(raw)
        self._body_dirty = True
        self.refresh_content()

    def set_running(self, arguments: Mapping[str, Any] | None) -> None:
        self.status = "running"
        incoming = dict(arguments or {})
        if incoming:
            self.arguments = incoming
            self._apply_activity(take_activity(self.arguments))
        self._body_dirty = True
        self.refresh_content()

    def _apply_activity(self, activity: Any) -> None:
        self.activity_verb = activity.verb
        self.activity_reason = activity.reason
        self.activity_group = activity.group

    def set_result(self, result: Any, outcome: ToolOutcome | None = None) -> None:
        """Finish the card. ``outcome`` carries payload fields; without it
        (old sessions) duration and status are derived as before."""
        if outcome is not None and outcome.duration_ms is not None:
            self._duration = outcome.duration_ms / 1000
        elif self._duration is None:
            self._duration = max(0.0, monotonic() - self._started_at)
        if outcome is not None:
            self.status = "failed" if outcome.failed else "done"
            self.exit_code = outcome.exit_code
            self.summary = outcome.summary
        else:
            self.status = "failed" if str(result).startswith("error:") else "done"
        self.result = str(result or "")
        self._body_dirty = True
        self.refresh_content()

    def _tool_title(self) -> tuple[str, str]:
        return tool_label(self.tool_name)

    def _summary(self) -> str:
        return tool_detail(self.tool_name, self.arguments, self.raw_arguments)

    def _result_summary(self) -> str:
        return result_preview(self.tool_name, self.result)

    def _body_rows(self) -> list[Any]:
        rows: list[Any] = []
        summary = clip_text(self._summary(), 300)
        if summary:
            rows.append(Text(summary, style="#a4a4a4"))
        result = self._result_summary()
        if result:
            _label, icon = self._tool_title()
            result_color = "#d66b73" if self.status == "failed" else "#666666"
            rows.append(Text(f"{icon}  {result}", style=result_color))
        return rows

    def _refresh_status_class(self) -> None:
        if self._styled_status == self.status:
            return
        if self._styled_status is not None:
            self.remove_class(f"status-{self._styled_status}")
        self.add_class(f"status-{self.status}")
        self._styled_status = self.status

    def _refresh_header(self, label: str, summary: str) -> None:
        target = header_target(summary)
        values = (label, target, self.status)
        if values == self._header_values:
            return
        header = tool_header_text(label, target, self.status)
        # The label wraps to its text. A longer header needs a layout; a
        # status-only recolor does not.
        self._tool_label.update(header, layout=header.cell_length != self._header_cells)
        self._header_values = values
        self._header_cells = header.cell_length

    def _refresh_body(self) -> None:
        if self.collapsed or not self._body_dirty:
            return
        rows = Group(*self._body_rows())
        # Collapsed cards hide the body. An open card grows only when the
        # result wraps onto another line, which the fitted update measures.
        # Image chips are plain Statics and keep Textual's own update.
        if isinstance(self._body, SelectableStatic):
            self._body._update_fitted(rows)
        else:
            self._body.update(rows)
        self._body_dirty = False

    def refresh_content(self) -> None:
        label, _icon = self._tool_title()
        self._refresh_header(label, clip_text(self._summary(), 140))
        self._refresh_status_class()
        self._refresh_body()

    @property
    def duration(self) -> float | None:
        return self._duration

    def snapshot(self) -> ToolCallSnapshot:
        label, _icon = self._tool_title()
        return ToolCallSnapshot(
            call_id=self.call_id,
            tool_name=self.tool_name,
            label=label,
            detail=clip_text(self._summary(), 300),
            status=self.status,
            result=self._result_summary(),
            activity_verb=self.activity_verb,
            activity_reason=self.activity_reason,
            activity_group=self.activity_group,
            duration=self._duration,
            path=str(self.arguments.get("path") or ""),
            record=self.to_record() if self.status not in LIVE_STATUSES else None,
        )

    def to_record(self) -> ToolCallRecord:
        """This call as plain data, so a folded row can reopen its details."""
        return ToolCallRecord(
            call_id=self.call_id,
            tool_name=self.tool_name,
            arguments=dict(self.arguments),
            raw_arguments=self.raw_arguments,
            result=self.result,
            status=self.status,
            summary=self.summary,
            exit_code=self.exit_code,
            duration=self._duration,
        )

    def restore(self, record: ToolCallRecord) -> None:
        """Put an unmounted card into a recorded call's final state."""
        self.arguments = dict(record.arguments)
        self.raw_arguments = record.raw_arguments
        self.result = record.result
        self.status = record.status
        self.summary = record.summary
        self.exit_code = record.exit_code
        self._duration = record.duration
        self._body_dirty = True
        self.refresh_content()


class ImageChipBody(Static):
    """Tool-result body that opens an image modal when clicked."""

    def action_open_image(self) -> None:
        self._open_owner_preview()

    def on_click(self, event: events.Click) -> None:
        if self._open_owner_preview():
            event.stop()

    def _open_owner_preview(self) -> bool:
        node = self.parent
        while node is not None:
            if isinstance(node, GenerateImageWidget):
                return node.open_preview()
            node = node.parent
        return False


class GenerateImageWidget(ToolCallWidget):
    """Path-oriented generate_image card with a clickable `[Image 1]` preview."""

    keep_in_transcript = True

    def __init__(self, call_id: str, tool_name: str, *, workspace: Path | None = None) -> None:
        self.workspace = workspace
        super().__init__(call_id, tool_name)

    def _make_body(self) -> Static:
        return ImageChipBody()

    def _tool_title(self) -> tuple[str, str]:
        return ("Image", "└")

    def _summary(self) -> str:
        return str(self.arguments.get("path") or self.raw_arguments)

    def _result_summary(self) -> str:
        return generate_image_result(self.result)

    def set_result(self, result: Any, outcome: ToolOutcome | None = None) -> None:
        super().set_result(result, outcome)
        if self.status == "done":
            self.collapsed = False

    def _body_rows(self) -> list[Any]:
        rows: list[Any] = []
        summary = clip_text(self._summary(), 300)
        if summary:
            rows.append(Text(summary, style="#a4a4a4"))
        if self.status == "failed":
            if self.result:
                rows.append(Text(f"└  {self.result}", style="#d66b73"))
            return rows
        if self.status == "done":
            chip = Text()
            chip.append(IMAGE_CHIP, style=Style(color="#87b5b1", bold=True, underline=True))
            detail = self._result_summary()
            if detail:
                chip.append(f"  {detail}", style="#666666")
            rows.append(chip)
        return rows

    def open_preview(self) -> bool:
        workspace = self.workspace
        path = str(self.arguments.get("path") or "")
        if workspace is None or not path or self.status == "failed":
            return False
        try:
            root = workspace.resolve()
            candidate = Path(path).expanduser()
            target = candidate.resolve() if candidate.is_absolute() else (root / candidate).resolve()
            if not target.is_file():
                return False
            image = ImageAttachment.from_path(target, IMAGE_CHIP)
        except OSError:
            return False
        self.app.push_screen(ImageModal(image))
        return True


class ReadFileWidget(ToolCallWidget):
    """Compact, path-oriented presentation for the read_file tool."""

    def _tool_title(self) -> tuple[str, str]:
        return ("Read", "└")

    def _summary(self) -> str:
        return read_file_detail(self.arguments, self.raw_arguments)

    def _result_summary(self) -> str:
        lines = self.summary["lines"] if self.summary is not None else None
        return read_file_result(self.result, lines)

    def detail_views(self) -> list[tuple[str, Callable[[bool], list[Any]]]]:
        return [("Content", self._wrapped(self.detail_rows)), ("Arguments", self._argument_rows)]

    def _path(self) -> str:
        path = self.arguments.get("path") or string_field(self.raw_arguments or "", "path")
        return str(path or "")

    def detail_request(self) -> Text | None:
        """The path, and the lines that came back when it was not the whole file."""
        path = self._path()
        if not path:
            return super().detail_request()
        request = Text(path, style=colour("foreground"))
        start, source, _note = strip_line_numbers(self.result)
        partial = start > 1 or self.arguments.get("limit")
        if self.result and not self.result.startswith("error:") and partial and source:
            last = start + len(source.split("\n")) - 1
            request.append(f"  lines {start}–{last}", style=colour("muted"))
        return request

    def detail_rows(self, *, wrap: bool = False) -> list[Any]:
        if not self.result:
            return [Text("Nothing read.", style=colour("muted"))]
        if self.result.startswith("error:"):
            return [Text(self.result, style=colour("keyword"))]
        start, source, note = strip_line_numbers(self.result)
        rows: list[Any] = [
            code_view(source, lexer=lexer_for_path(self._path(), source), wrap=wrap, start_line=start)
        ]
        if note:
            rows.append(Text(note.strip("<>"), style=colour("muted")))
        return rows

    def detail_plain(self) -> str:
        """The file text as it is on disk, without the tool's line numbers."""
        _start, source, _note = strip_line_numbers(self.result)
        return "\n\n".join(part for part in (self._path(), source) if part)


class BashToolWidget(ToolCallWidget):
    """Bash card: the command on one header line and, while it runs, the tail
    of its streamed output; once finished, the collapsible command-and-result
    body. Output chunks and status changes only update text in place."""

    def __init__(self, call_id: str, tool_name: str) -> None:
        self._bash_label = Static(classes="bash-tool-label", markup=False)
        self._tail = Static(classes="bash-tool-tail", markup=False)
        self._tail.display = False
        # A fixed window: new chunks repaint the tail without a layout pass.
        self._tail.styles.height = LIVE_OUTPUT_TAIL_LINES
        self._tail_lines: deque[tuple[Stream, str]] = deque(maxlen=LIVE_OUTPUT_TAIL_LINES)
        self._partial_line = ""
        self._partial_stream: Stream = "stdout"
        super().__init__(call_id, tool_name)
        self.add_class("bash-tool")
        self._body.add_class("bash-tool-body")

    def compose(self):  # type: ignore[no-untyped-def]
        with BashToolHeader(classes="bash-tool-header"):
            yield self._bash_label
        yield self._tail
        yield self._body

    def append_output(self, chunk: str, stream: Stream = "stdout") -> None:
        """Take one streamed output chunk; only the tail's text changes.

        stderr lines render red. A stream switch ends the partial line. Only
        the newest characters of long lines are shown here; the final tool
        result is kept separately.
        """
        if self._partial_line and stream != self._partial_stream:
            self._tail_lines.append((self._partial_stream, self._partial_line))
            self._partial_line = ""
        lines = (self._partial_line + chunk).split("\n")
        self._partial_line = lines.pop()[-LIVE_OUTPUT_LINE_CHARS:]
        self._partial_stream = stream
        self._tail_lines.extend((stream, line[-LIVE_OUTPUT_LINE_CHARS:]) for line in lines[-LIVE_OUTPUT_TAIL_LINES:])
        self._refresh_tail()

    def _live_tail(self) -> list[tuple[Stream, str]]:
        if self.status not in LIVE_STATUSES:
            return []
        lines = list(self._tail_lines)
        if self._partial_line:
            lines.append((self._partial_stream, self._partial_line))
        return lines[-LIVE_OUTPUT_TAIL_LINES:]

    def _refresh_tail(self) -> None:
        lines = self._live_tail()
        if lines:
            tail = Text()
            for index, (stream, line) in enumerate(lines):
                if index:
                    tail.append("\n")
                tail.append(line, style="#d66b73" if stream == "stderr" else "")
            self._tail.update(tail, layout=False)
        if bool(lines) != self._tail.display:
            self._tail.display = bool(lines)

    def detail_title(self) -> Content:
        # ``_header_values`` here also carries the timing facts, so name the status directly.
        return tool_header_text("Bash", header_target(clip_text(self._summary(), 180)), self.status)

    def detail_request(self) -> Text | None:
        command = self._summary()
        if not command:
            return None
        request = Text("$ ", style=colour("muted"))
        request.append(command, style=colour("foreground"))
        return request

    def detail_views(self) -> list[tuple[str, Callable[[bool], list[Any]]]]:
        return [
            ("Output", self._wrapped(self.detail_rows)),
            ("Command", lambda wrap: [code_view(self._summary(), lexer="bash", wrap=wrap)]),
            ("Arguments", self._argument_rows),
        ]

    def detail_rows(self, *, wrap: bool = False) -> list[Any]:
        """The command's output; the command itself is shown once above it."""
        if not self.result:
            return [Text("No output.", style=colour("muted"))]
        return [code_view(self.result, lexer="text", wrap=wrap)]

    def refresh_content(self) -> None:
        target = header_target(clip_text(self._summary(), 180))
        facts = " · ".join(
            part
            for part in (
                f"exit {self.exit_code}" if self.exit_code else "",
                f"{self._duration:.1f}s" if self._duration is not None and self.status not in LIVE_STATUSES else "",
            )
            if part
        )
        values = ("Bash", target, f"{self.status} {facts}")
        if values != self._header_values:
            # The command streams in and facts arrive at completion: relayout only when
            # the text length changes, so output-tail ticks stay layout-free.
            header = tool_header_text("Bash", target, self.status, facts)
            # Output ticks keep the same length and stay layout-free. A longer
            # command wraps, so that change lays out.
            self._bash_label.update(header, layout=header.cell_length != self._header_cells)
            self._header_values = values
            self._header_cells = header.cell_length
        self._refresh_status_class()
        self._refresh_tail()
        self._refresh_body()


class PatchDiffWidget(ToolCallWidget):
    """Patch card: an Update header with the path and diff stats, expanding in
    place to the unified diff. Argument and status changes update it in place."""
    MAX_DIFF_LINES = 80

    def _tool_title(self) -> tuple[str, str]:
        return ("Update", "±")

    def _patch_path(self) -> str:
        return patch_path(self.arguments, self.raw_arguments, self.result)

    def _summary(self) -> str:
        """Keep live and collected Update rows on the same path-plus-stats line."""
        path = self._patch_path()
        summary_fields = self.summary
        if summary_fields is not None and summary_fields["added"] is not None and summary_fields["removed"] is not None:
            stats = f"+{summary_fields['added']} -{summary_fields['removed']}"
            return f"{path} {stats}" if path else stats
        summary = patch_summary(path, self._diff())
        if summary:
            return summary
        # Never the raw JSON: while old_str/new_str stream in before the path, the
        # header is just "Update" until there is a path or a diff to show.
        return path

    def __init__(self, call_id: str, tool_name: str) -> None:
        self._diff_key: tuple[str, str, str, int] | None = None
        self._diff_cache: list[str] = []
        super().__init__(call_id, tool_name)
        self.add_class("diff-tool")

    def _diff(self) -> list[str]:
        old = str(self.arguments.get("old_str") or "")
        new = str(self.arguments.get("new_str") or "")
        path = str(self.arguments.get("path") or "file")
        start = self._start_line()
        key = (path, old, new, start)
        if key == self._diff_key:
            return self._diff_cache
        self._diff_key = key
        self._diff_cache = make_unified_diff(old, new, start) if old or new else []
        return self._diff_cache

    def _start_line(self) -> int:
        """File line of the match from the protocol summary; 1 until it arrives."""
        reported = self.summary["start_line"] if self.summary is not None else None
        return reported if reported is not None else 1

    def detail_views(self) -> list[tuple[str, Callable[[bool], list[Any]]]]:
        return [
            ("Diff", self._wrapped(self.detail_rows)),
            ("Split", lambda wrap: [split_diff_view(self._diff(), wrap=wrap, lexer=self._lexer())]),
            ("Arguments", self._argument_rows),
        ]

    def detail_facts(self) -> list[tuple[str, str]]:
        added, removed = diff_stats(self._diff())
        facts = [(f"+{added}", colour("string")), (f"−{removed}", colour("keyword"))]
        if self.summary is not None and self.summary["start_line"] is not None:
            facts.append((f"line {self.summary['start_line']}", colour("muted")))
        return facts + super().detail_facts()

    def _lexer(self) -> str:
        return lexer_for_path(self._patch_path())

    def detail_request(self) -> Text | None:
        path = self._patch_path()
        return Text(path, style=colour("foreground")) if path else None

    def detail_rows(self, *, wrap: bool = False) -> list[Any]:
        """The diff with the file's line numbers, then what the tool reported."""
        rows: list[Any] = [diff_view(self._diff(), wrap=wrap, lexer=self._lexer())]
        if self.result:
            rows += [Text(""), Text(self.result, style=colour("muted"))]
        return rows

    def _diff_rows(self, *, limit: int, clip_result: bool) -> list[Any]:
        diff = self._diff()
        rows: list[Any] = []
        for line in diff[:limit]:
            if line.startswith("@@"):
                rows.append(Text(line, style="#6688a8"))
            elif line.startswith("+"):
                rows.append(Text(line, style="#8fc49a on #203026"))
            elif line.startswith("-"):
                rows.append(Text(line, style="#df8b91 on #352225"))
            else:
                rows.append(Text(line, style="#686868"))
        if len(diff) > limit:
            rows.append(Text(f"… {len(diff) - limit} diff lines hidden", style="#555555"))
        if self.result:
            result_color = "#d66b73" if self.status == "failed" else "#626262"
            result = clip_text(self.result, 260) if clip_result else self.result
            rows.append(Text(f"└  {result}", style=result_color))
        return rows

    def refresh_content(self) -> None:
        self._refresh_header("Update", self._summary())
        self._refresh_status_class()
        if self.collapsed or not self._body_dirty:
            return
        # The diff is hidden until the card opens. Measure it so a same-height
        # result does not relayout the transcript.
        rows = Group(*self._diff_rows(limit=self.MAX_DIFF_LINES, clip_result=True))
        if isinstance(self._body, SelectableStatic):
            self._body._update_fitted(rows)
        else:
            self._body.update(rows)
        self._body_dirty = False


def make_tool_widget(
    call_id: str, tool_name: str, *, workspace: Path | None = None
) -> ToolCallWidget:
    """Build the live card for a tool; ``workspace`` resolves generated-image paths."""
    if tool_name == "spawn_agent":
        from coding_agent.tui.runs import SubagentWidget

        return SubagentWidget(call_id, tool_name)
    if tool_name == "bash":
        return BashToolWidget(call_id, tool_name)
    if tool_name == "read_file":
        return ReadFileWidget(call_id, tool_name)
    if tool_name == "generate_image":
        return GenerateImageWidget(call_id, tool_name, workspace=workspace)
    if tool_name == "patch":
        return PatchDiffWidget(call_id, tool_name)
    return ToolCallWidget(call_id, tool_name)


def make_unified_diff(old: str, new: str, start_line: int = 1) -> list[str]:
    """Build display-ready unified diff lines for an exact-text edit.

    Hunks are numbered in file lines: ``start_line`` (where old_str matched in
    the file) is the line number of old_str's first line on both sides.
    """
    if not old and not new:
        return []
    offset = max(start_line, 1) - 1
    a, b = old.splitlines(), new.splitlines()
    lines: list[str] = []
    for group in SequenceMatcher(None, a, b).get_grouped_opcodes(3):
        first, last = group[0], group[-1]
        old_range = _hunk_range(first[1] + offset, last[2] + offset)
        new_range = _hunk_range(first[3] + offset, last[4] + offset)
        lines.append(f"@@ -{old_range} +{new_range} @@")
        for tag, i1, i2, j1, j2 in group:
            if tag == "equal":
                lines.extend(" " + line for line in a[i1:i2])
                continue
            if tag in {"replace", "delete"}:
                lines.extend("-" + line for line in a[i1:i2])
            if tag in {"replace", "insert"}:
                lines.extend("+" + line for line in b[j1:j2])
    return lines


def _hunk_range(start: int, stop: int) -> str:
    """A unified-diff range for 0-based ``[start, stop)``, as difflib writes it."""
    length = stop - start
    if length == 1:
        return str(start + 1)
    # A zero-length side names the line before the change.
    return f"{start + 1 if length else start},{length}"


def diff_stats(diff: list[str]) -> tuple[int, int]:
    """Count additions and deletions in display-ready diff lines."""
    additions = sum(line.startswith("+") and not line.startswith("+++") for line in diff)
    deletions = sum(line.startswith("-") and not line.startswith("---") for line in diff)
    return int(additions), int(deletions)


def patch_summary(path: str, diff: list[str]) -> str:
    """Path plus +/− counts for a patch card header."""
    if not diff:
        return path
    additions, deletions = diff_stats(diff)
    stats = f"+{additions} -{deletions}"
    return f"{path} {stats}" if path else stats
