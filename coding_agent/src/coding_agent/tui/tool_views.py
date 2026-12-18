from __future__ import annotations

import json
import re
from collections import deque
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from pathlib import Path
from time import monotonic
from typing import TYPE_CHECKING, Any, Callable, Final, Mapping, Sequence

from rich.console import Group
from rich.style import Style
from rich.text import Text
from textual import events
from textual.binding import Binding
from textual.containers import Container, Horizontal
from textual.content import Content
from textual.message import Message
from textual.widgets import Collapsible, Input, Static

from coding_agent.tools.summary import ToolSummary
from coding_agent.tui.base import ModalBase, ModalCloseButton, ModalScroll
from coding_agent.tui.images import ImageAttachment, ImageModal
from coding_agent.tui.theme import CONTENT_MODAL_CSS, textual_color
from coding_agent.tui.tools import (
    CallTally,
    CountedCall,
    ToolCallRecord,
    arguments_view,
    choose_completion_verb,
    code_view,
    colour,
    diff_view,
    explored_count_label,
    generate_image_result,
    header_target,
    is_exploring,
    lexer_for_path,
    note,
    parse_activity,
    patch_path,
    read_file_detail,
    read_file_result,
    result_preview,
    split_diff_view,
    string_field,
    strip_activity_json,
    strip_line_numbers,
    take_activity,
    tool_detail,
    tool_header_text,
    tool_label,
)
from coding_agent.tui.blocks import SelectableStatic
from coding_agent.tui.transcript import clip_text, compact_json, return_composer_focus

if TYPE_CHECKING:
    from core_ai.types import Content

    from coding_agent.tools.bash import Stream



















































LIVE_STATUSES = frozenset({"preparing", "running"})


SHIMMER_COLORS = ("#6f5930", "#94733a", "#bd9145", "#e2b85f", "#f0d58a", "#d7a84b", "#a77f3d")


SHIMMER_SECONDS = 0.12


ROW_META = "tool_row"


@dataclass(frozen=True)
class ThoughtSnapshot:

    title: str
    content: str = ""


@dataclass(frozen=True)
class ToolCallSnapshot:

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
    path: str = ""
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
    if status == "failed":
        return NESTED_VERB_FAILED
    if status in LIVE_STATUSES:
        return NESTED_VERB_RUNNING
    return NESTED_VERB


def detail_preview(content: str, limit: int) -> str:
    from coding_agent.tui.thinking import thinking_plain_text

    return clip_text(thinking_plain_text(content), limit)


def guide_glyphs(is_last: bool) -> tuple[str, str]:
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
    row = row or Style()
    text.append("\n")
    text.append(guide, style=styles[NESTED_GUIDE])
    text.append(" ", style=row)
    text.append(verb, style=styles[verb_component(status)] + row)
    if args:
        text.append(f" {args}", style=styles[NESTED_ARGS] + row)


def append_continuation(text: Text, styles: Mapping[str, Style], guide: str, content: str) -> None:
    text.append("\n")
    text.append(guide, style=styles[NESTED_GUIDE])
    text.append(f" {detail_preview(content, 220)}", style=styles[NESTED_DETAIL])


class ToolCallSummary(SelectableStatic, can_focus=True):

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
        self.user_expanded = False
        self._hover: int | None = None
        self._shimmer_step = 0
        self._shimmer_timer = None
        self._tally = CallTally()
        self._thoughts = 0
        super().__init__(classes="tool-call-summary", markup=False)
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
        self.refresh(layout=layout)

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
        index = self.call_ids.index(snapshot.call_id)
        previous = self.calls[index]
        self.calls[index] = snapshot
        self.entries[self.entries.index(previous)] = snapshot
        self._note_removed(previous)
        self._note_added(snapshot)
        self.title = self._summary_title()
        self._mark_failures()
        self._sync_shimmer()
        self._refresh_rows(layout=self.is_expanded)

    def on_mount(self) -> None:
        self._sync_shimmer()

    def _sync_shimmer(self) -> None:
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
        self.is_expanded = not self.is_expanded
        self.user_expanded = self.is_expanded
        self.refresh(layout=True)

    def close(self) -> None:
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
        return "\n".join(
            entry.title if isinstance(entry, ThoughtSnapshot) else entry.label
            for entry in self.entries
        )


class CompletedRunSummary(ToolCallSummary):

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

    def on_click(self, event: events.Click) -> None:
        index = event.style.meta.get(TAB_META)
        if isinstance(index, int) and isinstance(self.screen, ToolCallModal):
            event.stop()
            self.screen.action_show_view(index)


class ToolCallModal(ModalBase[None]):

    BINDINGS = [
        ("slash", "focus_search", "Search"),
        ("w", "toggle_wrap", "Wrap"),
        ("y", "copy_detail", "Copy"),
        Binding("tab", "cycle_view(1)", "Next view", show=False, priority=True),
        Binding("shift+tab", "cycle_view(-1)", "Previous view", show=False, priority=True),
        *[Binding(str(number), f"show_view({number - 1})", show=False) for number in range(1, 10)],
    ]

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

    class Toggle(Message):
        def __init__(self, *, full: bool = False, undo_first_click: bool = False) -> None:
            self.full = full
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

    status: str
    duration_ms: int | None = None
    exit_code: int | None = None
    summary: ToolSummary | None = None

    @classmethod
    def from_payload(cls, payload: Mapping[str, Any]) -> "ToolOutcome | None":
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
    @property
    def keep_in_transcript(self) -> bool:
        return not is_exploring(self.tool_name)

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
        if self.status in LIVE_STATUSES:
            return
        self.app.push_screen(ToolCallModal(self))

    def detail_title(self) -> Content:
        label, target, status = self._header_values or (self._tool_title()[0], "", self.status)
        return tool_header_text(label, target, status)

    def detail_views(self) -> list[tuple[str, Callable[[bool], list[Any]]]]:
        return [("Result", self._wrapped(self.detail_rows)), ("Arguments", self._argument_rows)]

    @staticmethod
    def _wrapped(rows: Callable[..., list[Any]]) -> Callable[[bool], list[Any]]:
        return lambda wrap: rows(wrap=wrap)

    def _argument_rows(self, wrap: bool) -> list[Any]:
        return [arguments_view(dict(self.arguments), self.raw_arguments, wrap=wrap)]

    def detail_facts(self) -> list[tuple[str, str]]:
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
        request = self._summary()
        return Text(request, style=colour("foreground")) if request else None

    def detail_rows(self, *, wrap: bool = False) -> list[Any]:
        if not self.result:
            return [Text("No result.", style=colour("muted"))]
        return [code_view(self.result, lexer="text", wrap=wrap)]

    def detail_plain(self) -> str:
        return "\n\n".join(part for part in (self._summary(), self.result) if part)

    def _watch_collapsed(self, collapsed: bool) -> None:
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
        self._tool_label.update(header, layout=header.cell_length != self._header_cells)
        self._header_values = values
        self._header_cells = header.cell_length

    def _refresh_body(self) -> None:
        if self.collapsed or not self._body_dirty:
            return
        rows = Group(*self._body_rows())
        if isinstance(self._body, SelectableStatic):
            self._body.update_fitted(rows)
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
        _start, source, _note = strip_line_numbers(self.result)
        return "\n\n".join(part for part in (self._path(), source) if part)


class BashToolWidget(ToolCallWidget):

    def __init__(self, call_id: str, tool_name: str) -> None:
        self._bash_label = Static(classes="bash-tool-label", markup=False)
        self._tail = Static(classes="bash-tool-tail", markup=False)
        self._tail.display = False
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
            header = tool_header_text("Bash", target, self.status, facts)
            self._bash_label.update(header, layout=header.cell_length != self._header_cells)
            self._header_values = values
            self._header_cells = header.cell_length
        self._refresh_status_class()
        self._refresh_tail()
        self._refresh_body()


class PatchDiffWidget(ToolCallWidget):
    MAX_DIFF_LINES = 80

    def _tool_title(self) -> tuple[str, str]:
        return ("Update", "±")

    def _patch_path(self) -> str:
        return patch_path(self.arguments, self.raw_arguments, self.result)

    def _summary(self) -> str:
        path = self._patch_path()
        summary_fields = self.summary
        if summary_fields is not None and summary_fields["added"] is not None and summary_fields["removed"] is not None:
            stats = f"+{summary_fields['added']} -{summary_fields['removed']}"
            return f"{path} {stats}" if path else stats
        summary = patch_summary(path, self._diff())
        if summary:
            return summary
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
        rows = Group(*self._diff_rows(limit=self.MAX_DIFF_LINES, clip_result=True))
        if isinstance(self._body, SelectableStatic):
            self._body.update_fitted(rows)
        else:
            self._body.update(rows)
        self._body_dirty = False


class McpToolWidget(ToolCallWidget):
    """One ``mcp`` gateway call: ``server › tool`` with its arguments and result."""

    PREVIEW_LINES = 6

    def __init__(self, call_id: str, tool_name: str) -> None:
        super().__init__(call_id, tool_name)
        self.add_class("mcp-tool")

    def _tool_title(self) -> tuple[str, str]:
        return ("MCP", "◇")

    def _field(self, key: str) -> str:
        value = self.arguments.get(key)
        if value is None:
            value = string_field(self.raw_arguments or "", key)
        return str(value or "").strip()

    @property
    def action(self) -> str:
        return self._field("action")

    @property
    def server(self) -> str:
        return self._field("server")

    @property
    def mcp_tool(self) -> str:
        return self._field("tool")

    def call_arguments(self) -> dict[str, Any]:
        value = self.arguments.get("arguments")
        if isinstance(value, str):
            try:
                value = json.loads(value)
            except ValueError:
                return {}
        return dict(value) if isinstance(value, Mapping) else {}

    def _result_kind(self) -> str:
        text = self.result.strip()
        if text.startswith("[{") and "'type': 'image'" in text:
            return "image"
        try:
            json.loads(text)
        except ValueError:
            return "text"
        return "json"

    def _result_summary(self) -> str:
        if not self.result:
            return ""
        if self._result_kind() == "image":
            return "image result"
        if self.action == "list":
            servers = [line for line in self.result.splitlines() if line and not line.startswith(" ")]
            return f"{len(servers)} server{'s' if len(servers) != 1 else ''} · " + ", ".join(
                line.split(" ", 1)[0] for line in servers
            )
        if self.action == "describe" and self.status != "failed":
            return "input schema loaded"
        return clip_text(self.result, 260)

    def _body_rows(self) -> list[Any]:
        rows: list[Any] = []
        if self.action == "call":
            arguments = compact_json(self.call_arguments())
            if arguments:
                rows.append(Text(clip_text(arguments, 300), style="#a4a4a4"))
        elif self._summary():
            rows.append(Text(self._summary(), style="#a4a4a4"))
        if self.result:
            color = "#d66b73" if self.status == "failed" else "#666666"
            if self._result_kind() == "image" or self.action != "call":
                rows.append(Text(f"◇  {self._result_summary()}", style=color))
            else:
                lines = self.result.strip().splitlines()
                for index, line in enumerate(lines[: self.PREVIEW_LINES]):
                    prefix = "◇  " if index == 0 else "   "
                    rows.append(Text(prefix + clip_text(line, 200), style=color))
                if len(lines) > self.PREVIEW_LINES:
                    rows.append(Text(f"   … {len(lines) - self.PREVIEW_LINES} more lines · o to open", style="#555555"))
        return rows

    def detail_request(self) -> Text | None:
        request = Text("", style=colour("foreground"))
        if self.action == "call" and self.server and self.mcp_tool:
            request.append(self.server, style=colour("accent"))
            request.append(" › ", style=colour("muted"))
            request.append(self.mcp_tool, style=colour("foreground"))
            return request
        summary = self._summary()
        return Text(summary, style=colour("foreground")) if summary else None

    def detail_facts(self) -> list[tuple[str, str]]:
        facts = [(self.action or "mcp", colour("muted"))]
        info = self._tool_info()
        if info is not None and info.read_only:
            facts.append(("read-only", colour("string")))
        elif info is not None and info.destructive:
            facts.append(("destructive", colour("keyword")))
        return facts + super().detail_facts()

    def detail_rows(self, *, wrap: bool = False) -> list[Any]:
        if not self.result:
            return [Text("No result.", style=colour("muted"))]
        if self.status == "failed":
            return [Text(self.result, style=colour("keyword"))]
        kind = self._result_kind()
        if kind == "json":
            pretty = json.dumps(json.loads(self.result), indent=2, ensure_ascii=False)
            return [code_view(pretty, lexer="json", wrap=wrap)]
        if kind == "image":
            return [Text("The server returned an image; the model received it.", style=colour("muted"))]
        return [code_view(self.result, lexer="text", wrap=wrap)]

    def _call_argument_rows(self, wrap: bool) -> list[Any]:
        arguments = self.call_arguments()
        if not arguments:
            return [Text("No arguments.", style=colour("muted"))]
        return [code_view(json.dumps(arguments, indent=2, ensure_ascii=False), lexer="json", wrap=wrap)]

    def _tool_info(self) -> Any:
        try:
            manager = self.app._agent.mcp  # type: ignore[attr-defined]
        except Exception:
            return None
        connection = manager.get(self.server) if self.server else None
        return connection.tool(self.mcp_tool) if connection is not None and self.mcp_tool else None

    def _schema_rows(self, wrap: bool) -> list[Any]:
        info = self._tool_info()
        if info is None:
            return [Text("The server is not connected, so its schema is unavailable.", style=colour("muted"))]
        rows: list[Any] = []
        if info.description:
            rows += [Text(info.description, style=colour("foreground")), Text("")]
        rows.append(code_view(json.dumps(info.input_schema, indent=2, ensure_ascii=False), lexer="json", wrap=wrap))
        return rows

    def detail_views(self) -> list[tuple[str, Callable[[bool], list[Any]]]]:
        views: list[tuple[str, Callable[[bool], list[Any]]]] = [("Result", self._wrapped(self.detail_rows))]
        if self.action == "call":
            views.append(("Arguments", self._call_argument_rows))
        if self.server and self.mcp_tool:
            views.append(("Schema", self._schema_rows))
        views.append(("Raw", self._argument_rows))
        return views

    def detail_plain(self) -> str:
        return "\n\n".join(part for part in (self._summary(), self.result) if part)


def make_tool_widget(
    call_id: str, tool_name: str, *, workspace: Path | None = None
) -> ToolCallWidget:
    if tool_name == "spawn_agent":
        from coding_agent.tui.subagents import SubagentWidget

        return SubagentWidget(call_id, tool_name)
    if tool_name == "bash":
        return BashToolWidget(call_id, tool_name)
    if tool_name == "read_file":
        return ReadFileWidget(call_id, tool_name)
    if tool_name == "generate_image":
        return GenerateImageWidget(call_id, tool_name, workspace=workspace)
    if tool_name == "patch":
        return PatchDiffWidget(call_id, tool_name)
    if tool_name == "mcp":
        return McpToolWidget(call_id, tool_name)
    return ToolCallWidget(call_id, tool_name)


def make_unified_diff(old: str, new: str, start_line: int = 1) -> list[str]:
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
    length = stop - start
    if length == 1:
        return str(start + 1)
    return f"{start + 1 if length else start},{length}"


def diff_stats(diff: list[str]) -> tuple[int, int]:
    additions = sum(line.startswith("+") and not line.startswith("+++") for line in diff)
    deletions = sum(line.startswith("-") and not line.startswith("---") for line in diff)
    return int(additions), int(deletions)


def patch_summary(path: str, diff: list[str]) -> str:
    if not diff:
        return path
    additions, deletions = diff_stats(diff)
    stats = f"+{additions} -{deletions}"
    return f"{path} {stats}" if path else stats
