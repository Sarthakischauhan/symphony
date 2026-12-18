from __future__ import annotations

from typing import Any, Callable

from rich.text import Text

from coding_agent.tui.tools import (
    code_view,
    colour,
    lexer_for_path,
    read_file_detail,
    read_file_result,
    string_field,
    strip_line_numbers,
)
from coding_agent.tui.widgets.call import ToolCallWidget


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
