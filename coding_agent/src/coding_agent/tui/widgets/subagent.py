from __future__ import annotations

from typing import TYPE_CHECKING, Any, Optional

from rich.text import Text

from coding_agent.tui.transcript import clip_text
from coding_agent.tui.widgets.call import BashToolHeader, ToolCallWidget

if TYPE_CHECKING:
    from coding_agent.tui.subagents import SubagentRecord


class SubagentWidget(ToolCallWidget):

    keep_in_transcript = True

    def __init__(self, call_id: str, tool_name: str) -> None:
        self.record: Optional[SubagentRecord] = None
        super().__init__(call_id, tool_name)
        self.add_class("subagent-call")

    def _tool_title(self) -> tuple[str, str]:
        return ("Subagent", "↳")

    def _summary(self) -> str:
        return (
            self.record.label
            if self.record
            else str(
                self.arguments.get("label")
                or self.arguments.get("prompt")
                or self.raw_arguments
            )
        )

    def _body_rows(self) -> list[Any]:
        prompt = (
            self.record.prompt
            if self.record
            else str(self.arguments.get("prompt") or "")
        )
        rows: list[Any] = []
        if prompt:
            rows.append(Text(clip_text(prompt, 240), style="#8aa8a5"))
        rows.append(Text("↳  click to open child transcript", style="underline #7186c7"))
        return rows

    def bind(self, record: SubagentRecord) -> None:
        self.record = record
        if self not in record._widgets:
            record._widgets.append(self)
        self.refresh_content()

    def refresh_content(self) -> None:
        if self.record is not None:
            self.status = {"completed": "done", "running": "running"}.get(self.record.status, "failed")
        super().refresh_content()

    def on_bash_tool_header_toggle(self, event: BashToolHeader.Toggle) -> None:
        event.stop()
        self.open_screen()

    def open_detail(self) -> None:
        pass

    def open_screen(self) -> bool:
        if self.record is None:
            self.app.notify("Child is starting; its session will be available shortly.")
            return False
        self.app.open_subagent(self.record)
        return True
