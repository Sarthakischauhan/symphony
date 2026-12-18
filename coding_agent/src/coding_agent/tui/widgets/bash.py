from __future__ import annotations

from collections import deque
from typing import TYPE_CHECKING, Any, Callable, Final

from rich.text import Text
from textual.content import Content
from textual.widgets import Static

from coding_agent.tui.tools import code_view, colour, header_target, tool_header_text
from coding_agent.tui.transcript import clip_text
from coding_agent.tui.widgets.call import LIVE_STATUSES, BashToolHeader, ToolCallWidget

if TYPE_CHECKING:
    from coding_agent.sandbox.executor import Stream

LIVE_OUTPUT_TAIL_LINES: Final = 6

LIVE_OUTPUT_LINE_CHARS: Final = 4096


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
