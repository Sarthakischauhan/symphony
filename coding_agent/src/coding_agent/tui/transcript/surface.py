from __future__ import annotations

from pathlib import Path
from time import monotonic
from typing import TYPE_CHECKING, Any, Mapping, Optional

from textual import events
from textual.widget import Widget

from coding_agent.tui.transcript.messages import AssistantMessage, Notice, RunSummary
from coding_agent.tui.transcript.scroll import ArtifactsScreen, TranscriptScroll
from coding_agent.tui.welcome import Welcome

if TYPE_CHECKING:
    from coding_agent.tools.bash import Stream
    from coding_agent.tui.widgets.call import (
        ToolCallSnapshot,
        ToolCallSummary,
        ToolCallWidget,
        ToolOutcome,
    )


class TranscriptSurface:
    _thought_since: float | None = None

    def _mount_transcript(self, widget: Widget) -> None:
        self.query_one("#transcript", TranscriptScroll).add_row(widget)

    def set_assistant(self, text: str, *, new: bool = False) -> None:
        if new or self._assistant is None:
            if self._thinking is not None:
                self._thinking.set_visible(False)
            self._assistant = AssistantMessage(text, streaming=True)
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
        from coding_agent.tui.process import RunProcess, ThinkingStatus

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
        self._thought_since = monotonic()
        if self._process is not None:
            self._process.place_thinking_last()

    def _mount_process_item(self, widget: Widget) -> None:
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
        from coding_agent.tui.process import ReasoningWidget

        if new or self._reasoning is None:
            if self._thinking is not None:
                self._thinking.set_visible(False)
            self._reasoning = ReasoningWidget(text, started_at=self._thought_since)
            self._mount_process_item(self._reasoning)
        else:
            self._reasoning.set_content(text)

    def finish_reasoning(self) -> None:
        if self._reasoning is None:
            return
        self._reasoning.complete()
        self._thought_since = self._reasoning.last_update
        self._reasoning = None

    def add_tool(self, call_id: str, name: str) -> None:
        self._show_tool(self._new_tool(call_id, name))

    def _new_tool(self, call_id: str, name: str) -> ToolCallWidget:
        from coding_agent.tui.widgets.call import make_tool_widget

        if self._thinking is not None:
            self._thinking.set_visible(False)
        tool = make_tool_widget(call_id, name, workspace=self.workspace)
        self._tools[call_id] = tool
        return tool

    def _show_tool(self, tool: ToolCallWidget) -> None:
        from coding_agent.tui.widgets.call import LIVE_STATUSES

        if tool.keep_in_transcript and not (
            self._process is not None and self._process.completed and tool.status not in LIVE_STATUSES
        ):
            if tool.parent is None and not self.query_one("#transcript", TranscriptScroll).reveal(tool):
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
        from coding_agent.tui.widgets.call import ToolCallSummary

        group = self._open_tool_group
        if group is not None and group.accepts(snapshot):
            return group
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
        outcome: ToolOutcome | None = None,
    ) -> None:
        tool = self._tools.get(call_id)
        if tool is None:
            if call_id in self._tool_groups:
                return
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
            del self._tools[call_id]

    def append_tool_output(self, call_id: str, chunk: str, stream: Stream = "stdout") -> None:
        from coding_agent.tui.widgets.bash import BashToolWidget

        tool = self._tools.get(call_id)
        if isinstance(tool, BashToolWidget):
            tool.append_output(chunk, stream)

    def add_notice(self, text: str, tone: str = "info") -> None:
        notice = Notice(text, tone)
        if self._busy and self._process is not None:
            self._mount_process_item(notice)
        else:
            self._mount_transcript(notice)

    def _dismiss_artifact_screen(self) -> None:
        from coding_agent.tui.base import dismiss_overlay

        for screen in tuple(self.screen_stack):
            if isinstance(screen, ArtifactsScreen):
                dismiss_overlay(screen)

    def remove_artifact(self, identifier: str) -> None:
        from coding_agent.tui.chrome import TopBar

        self._session_artifacts = {key: value for key, value in self._session_artifacts.items() if key.name != identifier}
        self.query_one("#topbar", TopBar).set_artifact_count(len(self._session_artifacts))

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
        if event_type == "turn_recap":
            self.query_one("#transcript", TranscriptScroll).remove_recaps()
        widget = RunSummary(summary, label=label, event_type=event_type)
        if self._busy and self._process is not None:
            self._mount_process_item(widget)
        else:
            self._mount_transcript(widget)

    def finish_process(
        self, title: str, *, collapse: bool = True, verb: str = "", duration: str = ""
    ) -> None:
        from coding_agent.tui.widgets.call import LIVE_STATUSES

        self._close_tool_group()
        for call_id, tool in list(self._tools.items()):
            if tool.keep_in_transcript or tool.status not in LIVE_STATUSES:
                continue
            tool.cancel()
            group = self._tool_groups.get(call_id)
            if group is not None and call_id in group.call_ids:
                group.update_call(tool.snapshot())
            del self._tools[call_id]
        if self._process is not None:
            self._process.complete(title, collapse=collapse, verb=verb, duration=duration)
            summary = self._process.completed_summary
            if summary is not None:
                retained = set(self._process.timeline_items())
                for call_id in summary.call_ids:
                    self._tool_groups[call_id] = summary
                    tool = self._tools.get(call_id)
                    if tool is not None and tool not in retained and tool.status not in LIVE_STATUSES:
                        del self._tools[call_id]

    def mount_transcript(self, widget: Widget) -> None:
        self._mount_transcript(widget)

    def action_copy_selection(self) -> None:
        selected = self.screen.get_selected_text()
        if selected:
            self.app.copy_to_clipboard(selected)

    def on_mouse_up(self, event: events.MouseUp) -> None:
        if self.screen.get_selected_text():
            self.action_copy_selection()
            self.app.notify("Copied to clipboard!")
            self.screen.clear_selection()

    def action_clear_transcript(self) -> None:
        self.clear_transcript(Welcome(self.workspace))

    def clear_transcript(self, placeholder: Widget) -> None:
        self._dismiss_artifact_screen()
        transcript = self.query_one("#transcript", TranscriptScroll)
        transcript.clear_rows()
        transcript.show_placeholder(placeholder)
        self._assistant = None
        self._thinking = None
        self._reasoning = None
        self._process = None
        self._tools.clear()
        self._tool_groups.clear()
        self._open_tool_group = None
