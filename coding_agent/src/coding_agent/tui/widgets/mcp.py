"""MCP tool call widget for inspecting server calls, schemas, and JSON/image results."""

from __future__ import annotations

import json
from typing import Any, Callable, Mapping

from rich.text import Text

from coding_agent.tui.tools import code_view, colour, string_field
from coding_agent.tui.transcript import clip_text, compact_json
from coding_agent.tui.widgets.call import ToolCallWidget


class McpToolWidget(ToolCallWidget):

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


__all__ = ["McpToolWidget"]
