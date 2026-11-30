"""Transcript mounting mixed into CodingAgentApp.

Every transcript entry is mounted once and then updated in place. Groupable
tool calls become rows of one ``ToolCallSummary`` per consecutive stretch (the
render-time grouping fx does in ``tool_group_projection.zig``), so a status
change only re-renders that group's text. Following the newest output is
Textual's scroll anchor on ``#transcript``.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any, Mapping, Optional

from textual import events
from textual.app import ComposeResult
from textual.await_remove import AwaitRemove
from textual.containers import VerticalScroll
from textual.geometry import Offset
from textual.timer import Timer
from textual.widget import Widget

from coding_agent.tui.transcript.messages import (
    AssistantMessage,
    Notice,
    RunSummary,
    SelectableStatic,
)
from coding_agent.tui.transcript.welcome import Welcome
from coding_agent.tui.transcript.process import (
    ReasoningWidget,
    RunProcess,
    ThinkingStatus,
)
from coding_agent.tui.transcript.window import (
    DEFERRABLE_ROWS,
    FALLBACK_WIDTH,
    MARGIN_SCREENS,
    PARK_DELAY_S,
    PARK_SCREENS,
    ParkedRows,
    estimated_height,
    remount_safe,
    tail_start,
)

if TYPE_CHECKING:
    from coding_agent.tools.bash import Stream
    from coding_agent.tui.tools.calls import ToolOutcome
    # tools.* imports transcript.messages, so the runtime imports stay local.
    from coding_agent.tui.tools.calls import ToolCallWidget
    from coding_agent.tui.tools.snapshots import ToolCallSnapshot, ToolCallSummary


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
        if self.welcome is not None:
            self.welcome.remove()
            self.welcome = None

    def show_welcome(self, welcome: Welcome) -> None:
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
        self._pending.clear()
        self.welcome = None
        self.remove_children()

    def schedule_reconcile(self) -> None:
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
            elif child is not anchor and remount_safe(child) and (region.bottom <= far_top or region.y >= far_bottom):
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

    def _show_parked(self, spacer: ParkedRows, top: int, near_top: float, near_bottom: float) -> bool:
        span = spacer.span(top, near_top, near_bottom)
        if span is None:
            return False
        start, stop = span
        if not spacer.ready(start, stop):
            return False  # parked moments ago and still leaving; _reconcile_after looks again
        before, shown, before_heights = spacer.release(start, stop)
        if before:
            self.mount(ParkedRows(before, before_heights), before=spacer)
        self.mount(*shown, before=spacer)
        if not spacer.rows:
            spacer.remove()
        return True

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


class TranscriptSurface:
    """TranscriptView implementation mixed into CodingAgentApp."""

    def _mount_transcript(self, widget: Widget) -> None:
        self.query_one("#transcript", TranscriptScroll).add_row(widget)

    def finalize_transcript_history(self) -> None:
        """Freeze completed message renders after restoring history."""
        for message in self.query(".message"):
            if isinstance(message, SelectableStatic):
                message.freeze_render()

    def set_assistant(self, text: str, *, new: bool = False) -> None:
        if new or self._assistant is None:
            if self._thinking is not None:
                self._thinking.set_visible(False)
            self._assistant = AssistantMessage(text, streaming=True)
            # Keep assistant text in the run timeline so tools and text stay in
            # stream order: a later non-tool widget can close the open stretch.
            if self._process is not None and not self._process.completed:
                self._mount_process_item(self._assistant)
            else:
                self._mount_transcript(self._assistant)
        else:
            self._assistant.set_content(text, streaming=True)

    def finish_assistant(self) -> None:
        if self._assistant is not None:
            self._assistant.finish_stream()

    def invalidate_workspace_caches(self) -> None:
        self._file_index.invalidate()

    def set_thinking(self, text: str) -> None:
        if self._thinking is None:
            self._thinking = ThinkingStatus(text)
            self._process = RunProcess(self._thinking)
            self._mount_transcript(self._process)
        else:
            self._thinking.set_text(text)

    def set_working(self, detail: str = "") -> None:
        if self._thinking is None:
            self.set_thinking("Working")
        assert self._thinking is not None
        self._thinking.set_visible(True)
        self._thinking.set_working(detail)

    def set_churning(self, turn: int = 0) -> None:
        if self._thinking is None:
            self.set_thinking("Churning")
        assert self._thinking is not None
        self._thinking.set_visible(True)
        self._thinking.set_churning()
        if self._process is not None:
            self._process.place_thinking_last()

    def _mount_process_item(self, widget: Widget) -> None:
        """Append a run timeline entry; anything but a tool row ends the open group."""
        if self._process is None:
            self.set_thinking("Thinking…")
        assert self._process is not None
        self._close_tool_group()
        self._process.add_item(widget)

    def _close_tool_group(self) -> None:
        if self._open_tool_group is not None:
            self._open_tool_group.close()
            self._open_tool_group = None

    def set_reasoning(self, text: str, *, new: bool = False) -> None:
        if new or self._reasoning is None:
            if self._thinking is not None:
                self._thinking.set_visible(False)
            self._reasoning = ReasoningWidget(text)
            self._mount_process_item(self._reasoning)
        else:
            self._reasoning.set_content(text)

    def finish_reasoning(self) -> None:
        if self._reasoning is None:
            return
        self._reasoning.complete()
        self._reasoning = None

    def add_tool(self, call_id: str, name: str) -> None:
        self._show_tool(self._new_tool(call_id, name))

    def _new_tool(self, call_id: str, name: str) -> ToolCallWidget:
        from coding_agent.tui.tools.calls import make_tool_widget

        if self._thinking is not None:
            self._thinking.set_visible(False)
        tool = make_tool_widget(call_id, name, workspace=self.workspace)
        self._tools[call_id] = tool
        return tool

    def _show_tool(self, tool: ToolCallWidget) -> None:
        """Mount an action's card once, or place/update an exploring call in its group."""
        if tool.keep_in_transcript and not (
            self._process is not None and self._process.completed and tool.status in {"done", "failed"}
        ):
            if not tool.is_attached:
                self._mount_process_item(tool)
            return
        snapshot = tool.snapshot()
        if self._process is not None and self._process.completed:
            self._process.absorb_late_call(snapshot)
            self._tool_groups[tool.call_id] = self._process.completed_summary or self._tool_groups.get(tool.call_id)
            return
        group = self._tool_groups.get(tool.call_id)
        if group is not None:
            group.update_call(snapshot)
            return
        group = self._tool_group_for(snapshot)
        group.add_call(snapshot)
        self._tool_groups[tool.call_id] = group

    def _tool_group_for(self, snapshot: ToolCallSnapshot) -> ToolCallSummary:
        from coding_agent.tui.tools.snapshots import ToolCallSummary

        group = self._open_tool_group
        if group is not None and group.accepts(snapshot):
            return group
        # Folded from the start, like Grok Build: the counted header says what
        # the run is doing; a click opens the rows.
        group = ToolCallSummary(expanded=False)
        self._mount_process_item(group)
        self._open_tool_group = group
        return group

    def update_tool(
        self,
        call_id: str,
        *,
        tool_name: str = "tool",
        arguments: Optional[Mapping[str, Any]] = None,
        raw_arguments: str = "",
        status: str = "preparing",
        result: Any = None,
        outcome: "ToolOutcome | None" = None,
    ) -> None:
        tool = self._tools.get(call_id)
        if tool is None:
            if call_id in self._tool_groups:
                return  # a finished group row is final; its model is released
            tool = self._new_tool(call_id, tool_name)
        if status == "running":
            tool.set_running(arguments)
        elif status in {"done", "failed"}:
            tool.set_result(result, outcome)
            if status == "failed":
                tool.status = "failed"
                tool.refresh_content()
            if tool.tool_name in {"write_file", "patch", "bash"}:
                self.invalidate_workspace_caches()
        else:
            tool.set_arguments(arguments, raw_arguments)
        self._show_tool(tool)
        if not tool.keep_in_transcript and status in {"done", "failed"}:
            # The group row holds the finished call's snapshot. Dropping the
            # unmounted model keeps a session from retaining a widget tree
            # per finished call (and the GC work that comes with it).
            del self._tools[call_id]

    def append_tool_output(self, call_id: str, chunk: str, stream: "Stream" = "stdout") -> None:
        """Feed a streamed output chunk to its Bash card, in place."""
        from coding_agent.tui.tools.calls import BashToolWidget

        tool = self._tools.get(call_id)
        if isinstance(tool, BashToolWidget):
            tool.append_output(chunk, stream)

    def add_notice(self, text: str, tone: str = "info") -> None:
        notice = Notice(text, tone)
        if self._busy and self._process is not None:
            self._mount_process_item(notice)
        else:
            self._mount_transcript(notice)

    def add_artifact(self, title: str, detail: str, path: Path) -> None:
        from coding_agent.tui.chrome import TopBar, artifact_key

        self._session_artifacts[artifact_key(path)] = (title, detail, path)

        self.query_one("#topbar", TopBar).set_artifact_count(len(self._session_artifacts))

    def add_run_summary(
        self,
        summary: str,
        *,
        label: str = "summary so far",
        event_type: str = "run_summary",
    ) -> None:
        widget = RunSummary(summary, label=label, event_type=event_type)
        if self._busy and self._process is not None:
            self._mount_process_item(widget)
        else:
            self._mount_transcript(widget)

    def finish_process(
        self, title: str, *, collapse: bool = True, verb: str = "", duration: str = ""
    ) -> None:
        """Collect successful run work and retain the final reply and metrics."""
        self._close_tool_group()
        if self._process is not None:
            self._process.complete(title, collapse=collapse, verb=verb, duration=duration)
            summary = self._process.completed_summary
            if summary is not None:
                retained = set(self._process.timeline_items())
                for call_id in summary.call_ids:
                    # Old grouped widgets have also been folded away. Point
                    # their IDs at the surviving summary rather than retaining
                    # the detached groups for the rest of the session.
                    self._tool_groups[call_id] = summary
                    tool = self._tools.get(call_id)
                    if tool is not None and tool not in retained and tool.status in {"done", "failed"}:
                        del self._tools[call_id]

    def mount_transcript(self, widget: Widget) -> None:
        """Public adapter used by the persisted-history loader."""
        self._mount_transcript(widget)

    def mount_transcript_batch(self, widgets: list[Widget]) -> None:
        """Mount restored history in one layout pass instead of one per row."""
        self.prepend_transcript_batch(widgets)

    def prepend_transcript_batch(self, widgets: list[Widget]) -> None:
        """Insert older history above what is already visible, preserving scroll."""
        if not widgets:
            return
        self.query_one("#transcript", TranscriptScroll).prepend_rows(widgets)

    def action_copy_selection(self) -> None:
        """Copy the currently selected rendered transcript text to the clipboard."""
        selected = self.screen.get_selected_text()
        if selected:
            self.app.copy_to_clipboard(selected)

    def on_mouse_up(self, event: events.MouseUp) -> None:
        """Copy the drag selection, then clear its highlight."""
        if self.screen.get_selected_text():
            self.action_copy_selection()
            self.app.notify("Copied to clipboard!")
            self.screen.clear_selection()

    def action_clear_transcript(self) -> None:
        transcript = self.query_one("#transcript", TranscriptScroll)
        transcript.clear_rows()
        transcript.show_welcome(Welcome(self.workspace))
        self._assistant = None
        self._thinking = None
        self._reasoning = None
        self._process = None
        self._tools.clear()
        self._tool_groups.clear()
        self._open_tool_group = None
