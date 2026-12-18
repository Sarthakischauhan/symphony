"""Tool-call rows: what each tool is called, how its arguments and results read, and the widgets that show them."""
from __future__ import annotations

import json
import random
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Iterable, Mapping, Optional

from rich.console import Group
from rich.padding import Padding
from rich.style import Style
from rich.table import Table
from rich.text import Text
from textual.content import Content

from coding_agent.tools.summary import ToolSummary
from coding_agent.tui.theme import SYMPHONY_COLORS
from coding_agent.tui.transcript import clip_text, compact_json

if TYPE_CHECKING:
    from coding_agent.tui.tool_views import ToolCallWidget


def string_field(raw: str, key: str) -> Optional[str]:
    """Decoded value of the first complete ``"key": "..."`` string in ``raw``.

    ``raw`` may be a partial JSON blob, so this does not parse the whole
    document. Returns None when no complete string value for ``key`` exists.
    """
    match = re.search(rf'"{re.escape(key)}"\s*:\s*"((?:\\.|[^"\\])*)"', raw)
    if match is None:
        return None
    return json.loads(f'"{match.group(1)}"')


@dataclass(frozen=True, eq=False)
class ToolCallRecord:
    """Plain data for one finished call. Never holds a widget."""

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
        """An unmounted card in this call's final state, for the details modal."""
        from coding_agent.tui.tool_views import make_tool_widget

        tool = make_tool_widget(self.call_id, self.tool_name, workspace=workspace)
        tool.restore(self)
        return tool


EXPLORE_TOOLS = frozenset({"read_file", "search", "web_search"})


VISIBLE_ROWS = 10


@dataclass(frozen=True)
class Kind:
    past: str
    present: str
    one: str
    many: str


_KINDS: dict[str, Kind] = {
    "read_file": Kind("Read", "Reading", "file", "files"),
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


_BY_PATH = frozenset({"read_file", "patch", "write_file"})


@dataclass(frozen=True)
class CountedCall:
    """The few facts a fold label needs about one call."""

    tool_name: str
    path: str = ""
    running: bool = False
    failed: bool = False


def is_exploring(tool_name: str) -> bool:
    return tool_name in EXPLORE_TOOLS


def kind_of(tool_name: str) -> Kind:
    return _KINDS.get(tool_name, _OTHER)


class CallTally:
    """Running totals for one fold header.

    Adding or replacing a call touches one bucket. Rebuilding the label from
    every call on each status change was quadratic in the size of the group.
    """

    def __init__(self) -> None:
        self.counts: dict[Kind, int] = {}
        # How many current calls name each path. Distinct files are the
        # counts; a second read of the same file must not drop the file when
        # the first read is removed.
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


def counted_label(calls: Iterable[CountedCall]) -> tuple[str, bool, int]:
    """("Read 3 files, Searched 2 patterns", any running, failed count).

    One bucket per kind, in first-appearance order. Kinds that share words
    (two "Ran" kinds) stay separate buckets: "Ran 2 commands, Ran 1 tool".
    """
    tally = CallTally()
    for call in calls:
        tally.add(call)
    return tally.label(), tally.running > 0, tally.failed


TOOL_LABELS = {
    "bash": ("Bash", "$"),
    "search": ("Search", "⌕"),
    "web_search": ("Web Search", "⌕"),
    "write_file": ("Write", "+"),
    "generate_image": ("Image", "└"),
    "patch": ("Update", "±"),
    "read_file": ("Read", "└"),
    "save_artifact": ("Save Artifact", "◆"),
    "mcp": ("MCP", "◇"),
}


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
    if tool_name == "patch":
        return patch_path(args, raw_arguments)
    if tool_name == "mcp":
        from coding_agent.mcp_client.report import call_label

        partial = {key: string_field(raw_arguments or "", key) for key in ("action", "server", "tool")}
        merged = {**{k: v for k, v in partial.items() if v}, **args}
        return call_label(merged) or raw_arguments
    if tool_name in {"write_file", "generate_image", "read_file", "save_artifact"}:
        path = str(args.get("path") or "")
        if path:
            return path
        return compact_json(args) or raw_arguments
    return compact_json(args) or raw_arguments


def patch_path(arguments: Mapping[str, Any], raw_arguments: str = "", result: str = "") -> str:
    """Recover the target even when a restored patch has only its result."""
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
    """Status-colored tool name plus a muted target, without parsing the target as markup.

    ``facts`` (for example ``exit 2 · 1.4s``) trails the target in the status color.
    """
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
    """Show the protocol value beside the verb: path, command, or query."""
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
    """``lines`` is the payload summary's count; old sessions count the result."""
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


@dataclass(frozen=True)
class Activity:
    verb: str = ""
    reason: str = ""
    group: str = ""


_ACTIVITY_KEYS = ("activity", "verb", "reason", "goal", "group")


def parse_activity(activity: Mapping[str, Any] | str | None) -> Activity:
    """Normalize ``verb`` / ``reason`` / ``group`` from a tool activity mapping."""
    if isinstance(activity, str):
        return Activity(reason=_activity_text(activity))
    if not isinstance(activity, Mapping):
        return Activity()
    return Activity(
        verb=_activity_text(activity.get("verb")),
        reason=_activity_text(activity.get("reason") or activity.get("goal")),
        group=_activity_text(activity.get("group")),
    )


def take_activity(arguments: dict[str, Any]) -> Activity:
    """Pop UI activity from nested or flattened tool arguments and normalize it."""
    nested = arguments.pop("activity", None)
    parsed = parse_activity(nested)
    verb = parsed.verb or _activity_text(arguments.pop("verb", None))
    reason = parsed.reason or _activity_text(
        arguments.pop("reason", None) or arguments.pop("goal", None)
    )
    group = parsed.group or _activity_text(arguments.pop("group", None))
    return Activity(verb=verb, reason=reason, group=group)


def strip_activity_json(raw: str) -> str:
    """Drop nested and flattened activity fields from a raw JSON argument blob."""
    if not raw:
        return raw
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return raw
    if not isinstance(parsed, dict):
        return raw
    for key in _ACTIVITY_KEYS:
        parsed.pop(key, None)
    return json.dumps(parsed, separators=(",", ":"))


def explored_count_label(*, tool_count: int, thought_count: int) -> str:
    parts: list[str] = []
    if tool_count:
        noun = "tool" if tool_count == 1 else "tools"
        parts.append(f"{tool_count} {noun}")
    if thought_count:
        parts.append(f"{thought_count} thought{'s' if thought_count != 1 else ''}")
    return " · ".join(parts) or "0 tools"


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


def choose_completion_verb() -> str:
    """Pick a Claude-style verb for the completed-run collection."""
    return random.choice(COMPLETION_VERBS)


def _activity_text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""




































# --- code views -------------------------------------------------------------

MAX_CODE_LINES = 2000


def colour(token: str) -> str:
    """A colour of the active theme. ``diff_added`` and ``diff_removed`` are
    optional in a theme, so they fall back to its panel colours."""
    fallback = {"diff_added": "surface", "diff_removed": "overlay"}
    return SYMPHONY_COLORS.get(token) or SYMPHONY_COLORS[fallback.get(token, "foreground")]


def note(text: str) -> Text:
    """A dim line under a view: a truncation notice, or an empty result."""
    return Text(text, style=colour("muted"))


def highlighted(lines: list[str], lexer: str, *, wrap: bool = False) -> list[Text]:
    """Each line coloured by the theme's syntax styles, without a background,
    so a diff row's tint shows through. Highlighted as one block so a string
    or comment spanning lines keeps its colour."""
    if not lines:
        return []
    from rich.syntax import Syntax

    from coding_agent.tui.syntax import SYMPHONY_CODE_THEME

    syntax = Syntax("", lexer or "text", theme=SYMPHONY_CODE_THEME)
    block = syntax.highlight("\n".join(lines))
    rows = list(block.split("\n", allow_blank=True))[: len(lines)]
    for row in rows:
        row.style = Style.null()
        row.no_wrap = not wrap
        row.overflow = "fold" if wrap else "crop"
    return rows


def code_view(
    text: str,
    *,
    lexer: str = "text",
    limit: int = MAX_CODE_LINES,
    wrap: bool = False,
    start_line: int = 1,
) -> object:
    """Render text as a highlighted, numbered code view, truncating oversized results.

    ``start_line`` is the number the gutter starts at, so a read from line 40
    is numbered from 40.
    """
    lines = str(text or "").splitlines()
    if not lines:
        return note("No details yet.")
    hidden = max(0, len(lines) - limit)
    from rich.syntax import Syntax

    from coding_agent.tui.syntax import SYMPHONY_CODE_THEME

    body = Syntax(
        "\n".join(lines[:limit]),
        lexer or "text",
        theme=SYMPHONY_CODE_THEME,
        line_numbers=True,
        start_line=start_line,
        word_wrap=wrap,
    )
    if hidden:
        return Group(body, note(f"… {hidden} lines hidden"))
    return body


_READ_LINE = re.compile(r"^ *(\d+)\|")


def strip_line_numbers(text: str) -> tuple[int, str, str]:
    """Split read_file's ``N|line`` text into (first line number, source, note).

    The tool numbers every line for the model; the code view draws its own
    gutter, so the numbers come off here. A trailing line that is not numbered
    (the truncation notice) is returned as the note. Text that is not numbered
    this way comes back whole, starting at line 1.
    """
    lines = text.split("\n")
    first = _READ_LINE.match(lines[0]) if lines else None
    if first is None:
        return 1, text, ""
    start = expected = int(first.group(1))
    source: list[str] = []
    for index, line in enumerate(lines):
        match = _READ_LINE.match(line)
        if match is None or int(match.group(1)) != expected:
            note = "\n".join(lines[index:]).strip()
            return start, "\n".join(source), note
        source.append(line[match.end():])
        expected += 1
    return start, "\n".join(source), ""


def lexer_for_path(path: str, code: str = "") -> str:
    """The Pygments lexer for a file name, or ``text`` when there is none."""
    from pygments.lexers import get_lexer_for_filename
    from pygments.util import ClassNotFound

    name = Path(path.strip()).name
    if not name:
        return "text"
    try:
        lexer = get_lexer_for_filename(name, code)
    except ClassNotFound:
        return "text"
    return lexer.aliases[0] if lexer.aliases else "text"


_HUNK = re.compile(r"^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@")


def diff_view(lines: list[str], *, wrap: bool = False, lexer: str = "text") -> object:
    """A unified diff with the file's old and new line numbers and tinted rows.

    Each hunk header resets the counters, so the gutter shows where the edit
    sits in the file rather than its position in the diff. The code itself is
    highlighted for ``lexer``.
    """
    if not lines:
        return note("No changes.")
    shown = lines[:MAX_CODE_LINES]
    bodies = iter(highlighted([line[1:] for line in shown if not _HUNK.match(line)], lexer, wrap=wrap))
    gutter = colour("punctuation")
    added, removed = Style(bgcolor=colour("diff_added")), Style(bgcolor=colour("diff_removed"))
    table = Table.grid(expand=True, padding=(0, 1))
    table.add_column(justify="right", style=gutter, no_wrap=True)
    table.add_column(justify="right", style=gutter, no_wrap=True)
    table.add_column(width=1, no_wrap=True)
    table.add_column(ratio=1, no_wrap=not wrap, overflow="fold" if wrap else "crop")
    old = new = 0
    for line in shown:
        hunk = _HUNK.match(line)
        if hunk:
            old, new = int(hunk.group(1)), int(hunk.group(2))
            table.add_row("", "", "", Text(line, style=colour("attribute")))
            continue
        sign, body = line[:1], next(bodies)
        if sign == "+":
            table.add_row("", str(new), Text("+", style=colour("string")), body, style=added)
            new += 1
        elif sign == "-":
            table.add_row(str(old), "", Text("-", style=colour("keyword")), body, style=removed)
            old += 1
        else:
            table.add_row(str(old), str(new), "", body)
            old += 1
            new += 1
    if len(lines) > MAX_CODE_LINES:
        return Group(table, note(f"… {len(lines) - MAX_CODE_LINES} lines hidden"))
    return table


def _tinted(body: Text, tint: str) -> object:
    """A diff cell whose tint fills the whole column, not just the text."""
    return Padding(body, (0, 0), style=Style(bgcolor=tint), expand=True)


def split_diff_view(lines: list[str], *, wrap: bool = False, lexer: str = "text") -> object:
    """The same diff side by side: the old lines on the left, the new on the right.

    Removed and added runs pair up row by row, so a changed line sits beside
    its replacement. Numbers are the file's own lines, from the hunk headers.
    """
    if not lines:
        return note("No changes.")
    shown = lines[:MAX_CODE_LINES]
    bodies = iter(highlighted([line[1:] for line in shown if not _HUNK.match(line)], lexer, wrap=wrap))
    gutter = colour("punctuation")
    added, removed = colour("diff_added"), colour("diff_removed")
    table = Table.grid(expand=True, padding=(0, 1))
    table.add_column(justify="right", style=gutter, no_wrap=True)
    table.add_column(ratio=1)
    table.add_column(width=1, style=colour("edge"), no_wrap=True)
    table.add_column(justify="right", style=gutter, no_wrap=True)
    table.add_column(ratio=1)
    old_run: list[tuple[int, Text]] = []
    new_run: list[tuple[int, Text]] = []

    def flush() -> None:
        for index in range(max(len(old_run), len(new_run))):
            left = old_run[index] if index < len(old_run) else None
            right = new_run[index] if index < len(new_run) else None
            table.add_row(
                str(left[0]) if left else "",
                _tinted(left[1], removed) if left else "",
                "│",
                str(right[0]) if right else "",
                _tinted(right[1], added) if right else "",
            )
        old_run.clear()
        new_run.clear()

    old = new = 0
    for line in shown:
        hunk = _HUNK.match(line)
        if hunk:
            flush()
            old, new = int(hunk.group(1)), int(hunk.group(2))
            table.add_row("", Text(line, style=colour("attribute")), "│", "", "")
            continue
        sign, body = line[:1], next(bodies)
        if sign == "-":
            old_run.append((old, body))
            old += 1
        elif sign == "+":
            new_run.append((new, body))
            new += 1
        else:
            flush()
            table.add_row(str(old), body, "│", str(new), body.copy())
            old += 1
            new += 1
    flush()
    return table


def arguments_view(arguments: dict, raw: str = "", *, wrap: bool = False) -> object:
    """The call's arguments as the model sent them, as formatted JSON."""
    if arguments:
        return code_view(json.dumps(arguments, indent=2, ensure_ascii=False), lexer="json", wrap=wrap)
    if raw:
        return code_view(raw, lexer="json", wrap=wrap)
    return note("No arguments.")
