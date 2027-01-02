"""Folded tool-call summaries, completed run headers, and snapshot rows."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Any, Mapping, Sequence

from rich.style import Style
from rich.text import Text
from textual import events

from coding_agent.tui.blocks import SelectableStatic
from coding_agent.tui.tools import (
    CallTally,
    CountedCall,
    ToolCallRecord,
    choose_completion_verb,
    explored_count_label,
    header_target,
    is_exploring,
    parse_activity,
    patch_path,
    tool_detail,
    tool_label,
)
from coding_agent.tui.transcript import clip_text, return_composer_focus, split_notice

LIVE_STATUSES = frozenset({"preparing", "running"})

SHIMMER_COLORS = ("#6f5930", "#94733a", "#bd9145", "#e2b85f", "#f0d58a", "#d7a84b", "#a77f3d")

SHIMMER_SECONDS = 0.12

ROW_META = "tool_row"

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


@dataclass(frozen=True)
class ThoughtSnapshot:
    title: str
    content: str = ""


@dataclass(frozen=True)
class NoticeSnapshot:
    text: str
    tone: str = "info"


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
        marker = "×" if self.status == "failed" else "–" if self.status == "cancelled" else "✓"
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
        calls: Sequence[ToolCallSnapshot | ThoughtSnapshot | NoticeSnapshot] | None = None,
        *,
        expanded: bool = False,
    ) -> None:
        self.calls: list[ToolCallSnapshot] = []
        self.entries: list[ToolCallSnapshot | ThoughtSnapshot | NoticeSnapshot] = []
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
            elif isinstance(call, NoticeSnapshot):
                self.entries.append(call)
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
            if isinstance(entry, NoticeSnapshot):
                label, detail = split_notice(entry.text)
                status = (
                    "failed"
                    if entry.tone == "error"
                    else "running"
                    if entry.tone == "warning"
                    else "done"
                )
                append_nested_row(text, styles, guide, status, label or entry.text, detail)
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
        self._sync_shimmer(mounted=True)

    def on_unmount(self) -> None:
        if self._shimmer_timer is not None:
            self._shimmer_timer.stop()
            self._shimmer_timer = None

    def _sync_shimmer(self, *, mounted: bool = False) -> None:
        if not (mounted or self.is_mounted):
            return
        if self.running and self._shimmer_timer is None:
            self._shimmer_timer = self.set_interval(SHIMMER_SECONDS, self._advance_shimmer)
        elif not self.running and self._shimmer_timer is not None:
            self._shimmer_timer.stop()
            self._shimmer_timer = None

    def _advance_shimmer(self) -> None:
        self._shimmer_step = (self._shimmer_step + 1) % len(SHIMMER_COLORS)
        self.refresh()

    def settle_running(self, *, status: str = "cancelled") -> None:
        changed = False
        for index, call in enumerate(self.calls):
            if call.status not in LIVE_STATUSES:
                continue
            settled = replace(call, status=status)
            self.calls[index] = settled
            self.entries[self.entries.index(call)] = settled
            self._note_removed(call)
            self._note_added(settled)
            changed = True
        if not changed:
            self._sync_shimmer()
            return
        self.title = self._summary_title()
        self._mark_failures()
        self._sync_shimmer()
        self._refresh_rows(layout=self.is_expanded)

    def remove_call(self, call_id: str) -> None:
        index = self.call_ids.index(call_id)
        removed = self.calls.pop(index)
        self.entries.remove(removed)
        self._note_removed(removed)
        self.title = self._summary_title()
        self._mark_failures()
        self._sync_shimmer()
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
        from coding_agent.tui.widgets.modal import ToolCallModal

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
        lines: list[str] = []
        for entry in self.entries:
            if isinstance(entry, ThoughtSnapshot):
                lines.append(entry.title)
            elif isinstance(entry, NoticeSnapshot):
                lines.append(entry.text)
            else:
                lines.append(entry.label)
        return "\n".join(lines)


class CompletedRunSummary(ToolCallSummary):
    def __init__(
        self,
        calls: Sequence[ToolCallSnapshot | ThoughtSnapshot | NoticeSnapshot] | None = None,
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


__all__ = [
    "CompletedRunSummary",
    "LIVE_STATUSES",
    "NoticeSnapshot",
    "ThoughtSnapshot",
    "ToolCallSnapshot",
    "ToolCallSummary",
    "append_continuation",
    "append_nested_row",
    "detail_preview",
    "guide_glyphs",
    "snapshot_from_call",
    "verb_component",
]
