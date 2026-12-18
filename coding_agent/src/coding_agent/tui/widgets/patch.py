from __future__ import annotations

from difflib import SequenceMatcher
from typing import Any, Callable

from rich.console import Group
from rich.text import Text

from coding_agent.tui.blocks import SelectableStatic
from coding_agent.tui.tools import colour, diff_view, lexer_for_path, patch_path, split_diff_view
from coding_agent.tui.transcript import clip_text
from coding_agent.tui.widgets.call import ToolCallWidget


class PatchDiffWidget(ToolCallWidget):
    MAX_DIFF_LINES = 80

    def _tool_title(self) -> tuple[str, str]:
        return ("Update", "±")

    def _patch_path(self) -> str:
        return patch_path(self.arguments, self.raw_arguments, self.result)

    def _summary(self) -> str:
        path = self._patch_path()
        summary_fields = self.summary
        if summary_fields is not None and summary_fields["added"] is not None and summary_fields["removed"] is not None:
            stats = f"+{summary_fields['added']} -{summary_fields['removed']}"
            return f"{path} {stats}" if path else stats
        summary = patch_summary(path, self._diff())
        if summary:
            return summary
        return path

    def __init__(self, call_id: str, tool_name: str) -> None:
        self._diff_key: tuple[str, str, str, int] | None = None
        self._diff_cache: list[str] = []
        super().__init__(call_id, tool_name)
        self.add_class("diff-tool")

    def _diff(self) -> list[str]:
        old = str(self.arguments.get("old_str") or "")
        new = str(self.arguments.get("new_str") or "")
        path = str(self.arguments.get("path") or "file")
        start = self._start_line()
        key = (path, old, new, start)
        if key == self._diff_key:
            return self._diff_cache
        self._diff_key = key
        self._diff_cache = make_unified_diff(old, new, start) if old or new else []
        return self._diff_cache

    def _start_line(self) -> int:
        reported = self.summary["start_line"] if self.summary is not None else None
        return reported if reported is not None else 1

    def detail_views(self) -> list[tuple[str, Callable[[bool], list[Any]]]]:
        return [
            ("Diff", self._wrapped(self.detail_rows)),
            ("Split", lambda wrap: [split_diff_view(self._diff(), wrap=wrap, lexer=self._lexer())]),
            ("Arguments", self._argument_rows),
        ]

    def detail_facts(self) -> list[tuple[str, str]]:
        added, removed = diff_stats(self._diff())
        facts = [(f"+{added}", colour("string")), (f"−{removed}", colour("keyword"))]
        if self.summary is not None and self.summary["start_line"] is not None:
            facts.append((f"line {self.summary['start_line']}", colour("muted")))
        return facts + super().detail_facts()

    def _lexer(self) -> str:
        return lexer_for_path(self._patch_path())

    def detail_request(self) -> Text | None:
        path = self._patch_path()
        return Text(path, style=colour("foreground")) if path else None

    def detail_rows(self, *, wrap: bool = False) -> list[Any]:
        rows: list[Any] = [diff_view(self._diff(), wrap=wrap, lexer=self._lexer())]
        if self.result:
            rows += [Text(""), Text(self.result, style=colour("muted"))]
        return rows

    def _diff_rows(self, *, limit: int, clip_result: bool) -> list[Any]:
        diff = self._diff()
        rows: list[Any] = []
        for line in diff[:limit]:
            if line.startswith("@@"):
                rows.append(Text(line, style="#6688a8"))
            elif line.startswith("+"):
                rows.append(Text(line, style="#8fc49a on #203026"))
            elif line.startswith("-"):
                rows.append(Text(line, style="#df8b91 on #352225"))
            else:
                rows.append(Text(line, style="#686868"))
        if len(diff) > limit:
            rows.append(Text(f"… {len(diff) - limit} diff lines hidden", style="#555555"))
        if self.result:
            result_color = "#d66b73" if self.status == "failed" else "#626262"
            result = clip_text(self.result, 260) if clip_result else self.result
            rows.append(Text(f"└  {result}", style=result_color))
        return rows

    def refresh_content(self) -> None:
        self._refresh_header("Update", self._summary())
        self._refresh_status_class()
        if self.collapsed or not self._body_dirty:
            return
        rows = Group(*self._diff_rows(limit=self.MAX_DIFF_LINES, clip_result=True))
        if isinstance(self._body, SelectableStatic):
            self._body.update_fitted(rows)
        else:
            self._body.update(rows)
        self._body_dirty = False


def make_unified_diff(old: str, new: str, start_line: int = 1) -> list[str]:
    if not old and not new:
        return []
    offset = max(start_line, 1) - 1
    a, b = old.splitlines(), new.splitlines()
    lines: list[str] = []
    for group in SequenceMatcher(None, a, b).get_grouped_opcodes(3):
        first, last = group[0], group[-1]
        old_range = _hunk_range(first[1] + offset, last[2] + offset)
        new_range = _hunk_range(first[3] + offset, last[4] + offset)
        lines.append(f"@@ -{old_range} +{new_range} @@")
        for tag, i1, i2, j1, j2 in group:
            if tag == "equal":
                lines.extend(" " + line for line in a[i1:i2])
                continue
            if tag in {"replace", "delete"}:
                lines.extend("-" + line for line in a[i1:i2])
            if tag in {"replace", "insert"}:
                lines.extend("+" + line for line in b[j1:j2])
    return lines


def diff_stats(diff: list[str]) -> tuple[int, int]:
    additions = sum(line.startswith("+") and not line.startswith("+++") for line in diff)
    deletions = sum(line.startswith("-") and not line.startswith("---") for line in diff)
    return int(additions), int(deletions)


def patch_summary(path: str, diff: list[str]) -> str:
    if not diff:
        return path
    additions, deletions = diff_stats(diff)
    stats = f"+{additions} -{deletions}"
    return f"{path} {stats}" if path else stats


def _hunk_range(start: int, stop: int) -> str:
    length = stop - start
    if length == 1:
        return str(start + 1)
    return f"{start + 1 if length else start},{length}"
