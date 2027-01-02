from __future__ import annotations

import json
import random
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Iterable, Mapping, Optional

from textual.content import Content

from coding_agent.runtime.tool_summary import ToolSummary
from coding_agent.tui.transcript import clip_text, compact_json

if TYPE_CHECKING:
    from coding_agent.tui.widgets.call import ToolCallWidget


EXPLORE_TOOLS = frozenset({"read_file", "read_thread", "search", "web_search"})

VISIBLE_ROWS = 10

TOOL_LABELS = {
    "bash": ("Bash", "$"),
    "search": ("Search", "⌕"),
    "web_search": ("Web Search", "⌕"),
    "write_file": ("Write", "+"),
    "generate_image": ("Image", "└"),
    "patch": ("Update", "±"),
    "read_file": ("Read", "└"),
    "read_thread": ("Read Thread", "#"),
    "save_artifact": ("Save Artifact", "◆"),
    "mcp": ("MCP", "◇"),
}

COMPLETION_VERBS = (
    "Stargazed",
    "Cooked",
    "Pondered",
    "Noodled",
    "Wandered",
    "Tinkered",
    "Mused",
    "Orbited",
    "Whisked",
    "Grooved",
    "Spelunked",
    "Percolated",
    "Ruminated",
    "Concocted",
    "Meandered",
    "Incubated",
    "Harmonized",
    "Forged",
    "Sketched",
    "Vibed",
)

_BY_PATH = frozenset({"read_file", "patch", "write_file"})


@dataclass(frozen=True, eq=False)
class ToolCallRecord:
    call_id: str
    tool_name: str
    arguments: Mapping[str, Any] = field(default_factory=dict)
    raw_arguments: str = ""
    result: str = ""
    status: str = "done"
    summary: ToolSummary | None = None
    exit_code: int | None = None
    duration: float | None = None

    def widget(self, workspace: Path | None = None) -> ToolCallWidget:
        from coding_agent.tui.widgets.call import make_tool_widget

        tool = make_tool_widget(self.call_id, self.tool_name, workspace=workspace)
        tool.restore(self)
        return tool


@dataclass(frozen=True)
class Kind:
    past: str
    present: str
    one: str
    many: str


_KINDS: dict[str, Kind] = {
    "read_file": Kind("Read", "Reading", "file", "files"),
    "read_thread": Kind("Read", "Reading", "thread", "threads"),
    "search": Kind("Searched", "Searching", "pattern", "patterns"),
    "web_search": Kind("Searched", "Searching", "web query", "web queries"),
    "patch": Kind("Edited", "Editing", "file", "files"),
    "write_file": Kind("Wrote", "Writing", "file", "files"),
    "bash": Kind("Ran", "Running", "command", "commands"),
    "spawn_agent": Kind("Ran", "Running", "subagent", "subagents"),
    "ask_user": Kind("Asked", "Asking", "question", "questions"),
    "generate_image": Kind("Generated", "Generating", "image", "images"),
    "save_artifact": Kind("Saved", "Saving", "artifact", "artifacts"),
    "mcp": Kind("Used", "Using", "MCP tool", "MCP tools"),
}

_OTHER = Kind("Ran", "Running", "tool", "tools")


@dataclass(frozen=True)
class CountedCall:
    tool_name: str
    path: str = ""
    running: bool = False
    failed: bool = False


class CallTally:
    def __init__(self) -> None:
        self.counts: dict[Kind, int] = {}
        self.paths: dict[Kind, dict[str, int]] = {}
        self.running = 0
        self.failed = 0

    def add(self, call: CountedCall) -> None:
        kind = kind_of(call.tool_name)
        self.counts.setdefault(kind, 0)
        if call.tool_name in _BY_PATH and call.path:
            seen = self.paths.setdefault(kind, {})
            seen[call.path] = seen.get(call.path, 0) + 1
            if seen[call.path] == 1:
                self.counts[kind] += 1
        else:
            self.counts[kind] += 1
        self.running += call.running
        self.failed += call.failed

    def remove(self, call: CountedCall) -> None:
        kind = kind_of(call.tool_name)
        if call.tool_name in _BY_PATH and call.path:
            seen = self.paths.get(kind)
            count = seen.get(call.path, 0) if seen is not None else 0
            if count:
                assert seen is not None
                if count == 1:
                    del seen[call.path]
                    self.counts[kind] -= 1
                else:
                    seen[call.path] = count - 1
        elif kind in self.counts:
            self.counts[kind] -= 1
        self.running -= call.running
        self.failed -= call.failed

    def label(self) -> str:
        running = self.running > 0
        parts = []
        for kind, count in self.counts.items():
            if count <= 0:
                continue
            verb = kind.present if running else kind.past
            parts.append(f"{verb} {count} {kind.one if count == 1 else kind.many}")
        return ", ".join(parts)


def string_field(raw: str, key: str) -> Optional[str]:
    match = re.search(rf'"{re.escape(key)}"\s*:\s*"((?:\\.|[^"\\])*)"', raw)
    if match is None:
        return None
    return json.loads(f'"{match.group(1)}"')


def is_exploring(tool_name: str) -> bool:
    return tool_name in EXPLORE_TOOLS


def kind_of(tool_name: str) -> Kind:
    return _KINDS.get(tool_name, _OTHER)


def counted_label(calls: Iterable[CountedCall]) -> tuple[str, bool, int]:
    tally = CallTally()
    for call in calls:
        tally.add(call)
    return tally.label(), tally.running > 0, tally.failed


def tool_label(tool_name: str) -> tuple[str, str]:
    return TOOL_LABELS.get(tool_name, (tool_name.replace("_", " ").title(), "›"))


def tool_detail(
    tool_name: str,
    arguments: Mapping[str, Any] | None = None,
    raw_arguments: str = "",
) -> str:
    args = dict(arguments or {})
    if tool_name == "bash":
        return str(args.get("command") or raw_arguments)
    if tool_name in {"search", "web_search"}:
        return str(args.get("query") or args.get("pattern") or compact_json(args))
    if tool_name == "read_thread":
        return str(args.get("thread") or string_field(raw_arguments, "thread") or "")
    if tool_name == "patch":
        return patch_path(args, raw_arguments)
    if tool_name == "mcp":
        from coding_agent.commands.mcp_report import call_label

        partial = {key: string_field(raw_arguments or "", key) for key in ("action", "server", "tool")}
        merged = {**{k: v for k, v in partial.items() if v}, **args}
        return call_label(merged) or raw_arguments
    if tool_name in {"write_file", "generate_image", "read_file", "save_artifact"}:
        path = str(args.get("path") or "")
        if path:
            return path
        return compact_json(args) or raw_arguments
    if tool_name == "ask_user":
        return _ask_user_detail(args, raw_arguments)
    return compact_json(args) or raw_arguments


def _ask_user_detail(arguments: Mapping[str, Any], raw_arguments: str) -> str:
    questions = arguments.get("questions")
    if isinstance(questions, list) and questions:
        first = questions[0] if isinstance(questions[0], dict) else {}
        question = str(first.get("question") or "").strip()
        rest = len(questions) - 1
        if question and rest:
            return f"{question} (+{rest} more)"
        return question or f"{len(questions)} questions"
    return str(arguments.get("question") or string_field(raw_arguments, "question") or "").strip()


def patch_path(arguments: Mapping[str, Any], raw_arguments: str = "", result: str = "") -> str:
    path = str(arguments.get("path") or "").strip()
    if path:
        return path
    raw_path = string_field(raw_arguments, "path")
    if raw_path is not None:
        return raw_path
    for pattern in (
        r"^(?:patched|updated) (.+?)(?: \(|$)",
        r"^noop: .* in (.+?); no change",
        r"^old_str not found in (.+)$",
        r"^error: (?:file not found|not a file|file is not valid UTF-8 text): (.+)$",
        r"^error: failed to (?:read|write) (.+?): ",
    ):
        match = re.search(pattern, result, re.MULTILINE | re.IGNORECASE)
        if match:
            return match.group(1).strip()
    return ""


def tool_header_text(label: str, target: str, status: str, facts: str = "") -> Content:
    color = {
        "preparing": "#d7a84b",
        "running": "#d7a84b",
        "done": "#72a57a",
        "failed": "#d66b73",
    }.get(status, "#9aa7b2")
    parts: list[tuple[str, str]] = [(label, f"bold {color}")]
    if target:
        parts.append((f" {target}", "#9aa7b2"))
    if facts:
        parts.append((f"  {facts}", color))
    return Content.assemble(*parts)


def header_target(summary: str) -> str:
    text = " ".join(str(summary or "").split())
    if not text:
        return ""
    head, _, rest = text.partition(" ")
    if "/" in head or head.startswith(("~", ".")):
        leaf = head.replace("\\", "/").rstrip("/").split("/")[-1].strip()
        if leaf:
            return f"{leaf} {rest}".strip() if rest else leaf
    return text


def result_preview(tool_name: str, result: str) -> str:
    if not result:
        return ""
    if tool_name == "bash":
        return clip_text("\n".join(result.splitlines()[-4:]), 360)
    return clip_text(result, 260)


def read_file_detail(arguments: Mapping[str, Any], raw_arguments: str) -> str:
    path = arguments.get("path")
    if not path:
        path = string_field(raw_arguments or "", "path")
        if path is None:
            return raw_arguments
    offset = int(arguments.get("offset") or 1)
    limit = int(arguments.get("limit") or 0)
    if offset == 1 and not limit:
        return str(path)
    end = offset + limit - 1 if limit else "…"
    return f"{path}  lines {offset}–{end}"


def read_file_result(result: str, lines: int | None = None) -> str:
    if not result:
        return ""
    if result.startswith("error:"):
        return result
    if result.startswith("Read image ") or "[image:" in result:
        return result.splitlines()[0]
    count = len(result.splitlines()) if lines is None else lines
    size = len(result.encode("utf-8"))
    return f"Read {count} lines ({size:,} bytes)"


def generate_image_result(result: str) -> str:
    if not result:
        return ""
    if result.startswith("error:"):
        return result
    return result.splitlines()[0]


def explored_count_label(*, tool_count: int, thought_count: int) -> str:
    parts: list[str] = []
    if tool_count:
        noun = "tool" if tool_count == 1 else "tools"
        parts.append(f"{tool_count} {noun}")
    if thought_count:
        parts.append(f"{thought_count} thought{'s' if thought_count != 1 else ''}")
    return " · ".join(parts) or "0 tools"


def choose_completion_verb() -> str:
    return random.choice(COMPLETION_VERBS)
