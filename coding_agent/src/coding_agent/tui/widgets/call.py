from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from time import monotonic
from typing import Any, Callable, Mapping

from rich.console import Group
from rich.text import Text
from textual import events
from textual.containers import Horizontal
from textual.content import Content
from textual.message import Message
from textual.widgets import Collapsible, Static

from coding_agent.runtime.tool_summary import ToolSummary
from coding_agent.tui.blocks import SelectableStatic
from coding_agent.tui.tools import (
    ToolCallRecord,
    arguments_view,
    code_view,
    colour,
    header_target,
    is_exploring,
    result_preview,
    strip_activity_json,
    take_activity,
    tool_detail,
    tool_header_text,
    tool_label,
)
from coding_agent.tui.transcript import clip_text, return_composer_focus
from coding_agent.tui.widgets.summary import (
    LIVE_STATUSES,
    CompletedRunSummary,
    NoticeSnapshot,
    ThoughtSnapshot,
    ToolCallSnapshot,
    ToolCallSummary,
    snapshot_from_call,
    verb_component,
)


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
    def from_payload(cls, payload: Mapping[str, Any]) -> ToolOutcome | None:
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
        from coding_agent.tui.widgets.modal import ToolCallModal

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

    def cancel(self) -> None:
        if self.status not in LIVE_STATUSES:
            return
        if self._duration is None:
            self._duration = max(0.0, monotonic() - self._started_at)
        self.status = "cancelled"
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


def make_tool_widget(
    call_id: str, tool_name: str, *, workspace: Path | None = None
) -> ToolCallWidget:
    if tool_name == "spawn_agent":
        from coding_agent.tui.subagents import SubagentWidget

        return SubagentWidget(call_id, tool_name)
    if tool_name == "bash":
        from coding_agent.tui.widgets.bash import BashToolWidget

        return BashToolWidget(call_id, tool_name)
    if tool_name == "read_file":
        from coding_agent.tui.widgets.read import ReadFileWidget

        return ReadFileWidget(call_id, tool_name)
    if tool_name == "generate_image":
        from coding_agent.tui.widgets.image import GenerateImageWidget

        return GenerateImageWidget(call_id, tool_name, workspace=workspace)
    if tool_name == "patch":
        from coding_agent.tui.widgets.patch import PatchDiffWidget

        return PatchDiffWidget(call_id, tool_name)
    if tool_name == "mcp":
        from coding_agent.tui.widgets.mcp import McpToolWidget

        return McpToolWidget(call_id, tool_name)
    return ToolCallWidget(call_id, tool_name)


def _count(value: Any) -> int | None:
    return value if isinstance(value, int) else None


def __getattr__(name: str) -> object:
    if name == "McpToolWidget":
        from coding_agent.tui.widgets.mcp import McpToolWidget

        globals()[name] = McpToolWidget
        return McpToolWidget
    raise AttributeError(f"module 'coding_agent.tui.widgets.call' has no attribute {name!r}")


__all__ = [
    "BashToolHeader",
    "CompletedRunSummary",
    "LIVE_STATUSES",
    "NoticeSnapshot",
    "ThoughtSnapshot",
    "ToolCallSnapshot",
    "ToolCallSummary",
    "ToolCallWidget",
    "ToolOutcome",
    "make_tool_widget",
    "snapshot_from_call",
    "verb_component",
]
