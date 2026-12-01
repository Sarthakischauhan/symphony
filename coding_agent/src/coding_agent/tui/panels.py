"""Full-screen panels: the diff viewer, the @-file selector and the agent dashboard."""
from __future__ import annotations

import asyncio
import os
import re
import subprocess
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from rich.text import Text
from textual import events
from textual.binding import Binding
from textual.containers import Container, Horizontal
from textual.widgets import OptionList, Static, TextArea
from textual.widgets.option_list import Option
from textual.worker import get_current_worker

from coding_agent.addons.persistence.active import ActiveSession, list_active
from coding_agent.resources.usage import sample_usage
from coding_agent.tools.gitignore import DEFAULT_SKIP_DIRS, is_ignored
from coding_agent.tui.base import EmptyState, ModalBase, ModalCloseButton, ModalScroll
from coding_agent.tui.theme import DIFF_MODAL_CSS, SYMPHONY_COLORS
from coding_agent.tui.tool_views import diff_stats

if TYPE_CHECKING:
    from core_harness import CoreHarness


CARD_MOUNT_BATCH = 4


_HUNK_RE = re.compile(r"@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@(.*)")


GIT_DIFF_TIMEOUT_S = 10.0


def read_workspace_diff(workspace: Path) -> str:
    """Return the current workspace diff, or a user-facing failure message."""
    try:
        result = subprocess.run(
            # Context is intentional: the modal is a code review surface, not just a
            # change counter. It also makes the line-number gutter useful.
            ["git", "-C", str(workspace), "diff", "--unified=3", "--", "."],
            check=False,
            capture_output=True,
            text=True,
            timeout=GIT_DIFF_TIMEOUT_S,
        )
    except Exception as exc:  # noqa: BLE001
        return f"Failed to run git diff: {exc}"

    output = (result.stdout or "").strip()
    if output:
        return output
    if result.returncode != 0:
        err = (result.stderr or "").strip()
        return err or "git diff failed"
    return "No local changes found."


def split_diff(diff_text: str) -> list[tuple[str, str]]:
    """Split a Git diff into a path and body for each changed file."""
    files: list[tuple[str, str]] = []
    path = ""
    lines: list[str] = []
    for line in diff_text.splitlines():
        if line.startswith("diff --git "):
            if path:
                files.append((path, "\n".join(lines)))
            paths = line.removeprefix("diff --git ")
            path = paths.split(" b/", 1)[-1].removeprefix("b/")
            lines = []
        elif line.startswith(("index ", "--- ", "+++ ", "new file", "deleted file")):
            continue
        elif path:
            lines.append(line)

    if path:
        files.append((path, "\n".join(lines)))
    return files


def _numbered_diff(body: str) -> Text:
    """Render a unified patch with the compact gutter used by the diff modal."""
    # Diff rows must stay on one terminal line. Wrapping long generated source
    # makes continuation rows look like unnumbered diff lines.
    rendered = Text(no_wrap=True, overflow="crop")
    hunks = [match for line in body.splitlines() if (match := _HUNK_RE.match(line))]
    number_width = max(
        [2, *(len(match.group(1)) for match in hunks), *(len(match.group(3)) for match in hunks)]
    )
    # A patch can start with a hunk header followed by no context. Keep the
    # gutter stable and reserve one extra column for the change marker.
    old_line = new_line = 0

    for source in body.splitlines():
        match = _HUNK_RE.match(source)
        if match:
            old_line = int(match.group(1))
            new_line = int(match.group(3))
            # Keep the hunk marker aligned with the source below it. The section
            # name is retained because it is useful when scanning a large file.
            rendered.append(" " * (number_width + 5), style=SYMPHONY_COLORS["muted"])
            rendered.append(source, style="bold " + SYMPHONY_COLORS["function"])
            rendered.append("\n")
            continue

        if source.startswith("+"):
            line_number = new_line
            new_line += 1
            marker = "+"
            style = SYMPHONY_COLORS["string"] + " on " + SYMPHONY_COLORS.get("diff_added", SYMPHONY_COLORS["surface"])
        elif source.startswith("-"):
            line_number = old_line
            old_line += 1
            marker = "-"
            style = SYMPHONY_COLORS["keyword"] + " on " + SYMPHONY_COLORS.get("diff_removed", SYMPHONY_COLORS["overlay"])
        elif source.startswith(" "):
            line_number = new_line
            old_line += 1
            new_line += 1
            marker = " "
            style = SYMPHONY_COLORS["foreground"]
        else:
            line_number = 0
            marker = " "
            style = SYMPHONY_COLORS["muted"]

        number = str(line_number) if line_number else ""
        gutter = f"{number:>{number_width}} {marker} │ "
        content = source[1:] if source[:1] in {"+", "-", " "} else source
        rendered.append(gutter + content, style=style)
        rendered.append("\n")

    if rendered.plain.endswith("\n"):
        rendered = rendered[:-1]
    return rendered


class DiffFileCard(Container):
    """One changed file with its compact header and patch."""

    def __init__(self, path: str, body: str, *, patch: Text | None = None) -> None:
        self.path = path
        self.body = body
        # ``patch`` is the rendered body when a worker already built it.
        self.patch = patch
        self.additions, self.deletions = diff_stats(body.splitlines())
        super().__init__(classes="diff-file-card")

    def compose(self):  # type: ignore[no-untyped-def]
        stats = Text()
        stats.append(f"+{self.additions}", style="bold " + SYMPHONY_COLORS["string"])
        stats.append(f"  −{self.deletions}", style="bold " + SYMPHONY_COLORS["keyword"])
        with Horizontal(classes="diff-file-header"):
            yield Static("▾", classes="diff-file-chevron")
            yield Static(Text(self.path, style="bold " + SYMPHONY_COLORS["foreground"]), classes="diff-file-path")
            yield Static(stats, classes="diff-file-stats")
        patch = self.patch if self.patch is not None else _numbered_diff(self.body)
        yield Static(patch, classes="diff-patch", markup=False)

    def toggle_collapsed(self) -> bool:
        """Toggle this card and return whether it is now collapsed."""
        collapsed = self.has_class("collapsed")
        if collapsed:
            self.remove_class("collapsed")
        else:
            self.add_class("collapsed")
        self.query_one(".diff-file-chevron", Static).update("▸" if not collapsed else "▾")
        return not collapsed


class DiffModal(ModalBase[None]):
    """Fullscreen modal for inspecting one changed file at a time."""

    CSS = DIFF_MODAL_CSS
    BINDINGS = [
        Binding("escape", "close_modal", "Close", show=False, priority=True),
        Binding("n", "next_file", "Next file", show=False, priority=True),
        Binding("p", "previous_file", "Previous file", show=False, priority=True),
        Binding("enter", "toggle_collapse", "Collapse", show=False, priority=True),
    ]

    def __init__(self, workspace: Path) -> None:
        super().__init__()
        self.workspace = workspace
        self._file_data: list[tuple[str, str]] = []
        self._file_index = 0
        self._cards: list[DiffFileCard] = []

    def compose(self):  # type: ignore[no-untyped-def]
        # git diff can take seconds on a large tree. It runs in a worker after
        # mount; the frame and a loading state paint first.
        with Container(id="diff-pane", classes="modal-pane"):
            # Keep the left side compact, then use a dedicated spacer to pin the
            # file count and close affordance to the right edge.
            yield Horizontal(
                Static("diff", id="diff-title"),
                Static("", id="diff-path"),
                Static(
                    Text.assemble(
                        ("+0", "bold " + SYMPHONY_COLORS["string"]),
                        ("  ", SYMPHONY_COLORS["muted"]),
                        ("−0", "bold " + SYMPHONY_COLORS["keyword"]),
                    ),
                    id="diff-total-stats",
                ),
                Static("", id="diff-header-spacer"),
                Static("loading", id="diff-file-counter"),
                ModalCloseButton("esc  close", id="modal-close"),
                id="diff-header",
            )
            with ModalScroll(id="diff-body", classes="modal-body"):
                yield EmptyState("Loading diff", "Running git diff…", id="diff-loading")
            yield Static(
                "↑↓ scroll    n next file    p previous file    enter collapse    esc close",
                id="diff-hint",
                classes="modal-footer",
            )

    def on_mount(self) -> None:
        self.run_worker(self._read_diff, thread=True, group="workspace-diff", exit_on_error=False)

    def _read_diff(self) -> None:
        """Worker thread: run git, split and render the patches, then hand off."""
        diff_text = read_workspace_diff(self.workspace)
        files = split_diff(diff_text)
        patches = [_numbered_diff(file_body) for _path, file_body in files]
        if not get_current_worker().is_cancelled:
            self.app.call_from_thread(self._show_diff, diff_text, files, patches)

    async def _show_diff(
        self, diff_text: str, files: list[tuple[str, str]], patches: list[Text]
    ) -> None:
        if not self.is_attached:
            return  # closed while git was running
        self._file_data = files
        body = self.query_one("#diff-body", ModalScroll)
        await self.query_one("#diff-loading", EmptyState).remove()
        if not self._file_data:
            is_clean = diff_text.strip() in {"", "No local changes found."}
            self.query_one("#diff-file-counter", Static).update("0 files")
            await body.mount(EmptyState(
                "Working tree is clean" if is_clean else "Diff unavailable",
                diff_text.strip() or "There are no uncommitted changes to review.",
            ))
            return
        self._cards = [
            DiffFileCard(path, file_body, patch=patch)
            for (path, file_body), patch in zip(files, patches)
        ]
        for start in range(0, len(self._cards), CARD_MOUNT_BATCH):
            await body.mount_all(self._cards[start:start + CARD_MOUNT_BATCH])
            if start == 0:
                self._show_file(0, scroll=False)
            if not self.is_attached:
                return
            if start + CARD_MOUNT_BATCH < len(self._cards):
                await asyncio.sleep(0)

    def on_key(self, event: events.Key) -> None:
        """Keep modal shortcuts active while the scroll container has focus."""
        actions = {
            "n": self.action_next_file,
            "p": self.action_previous_file,
            "enter": self.action_toggle_collapse,
        }
        action = actions.get(event.key)
        if action is not None:
            event.stop()
            action()

    def _show_file(self, index: int, *, scroll: bool = True) -> None:
        if not self._cards:
            return
        for card in self._cards:
            card.remove_class("selected")
            card.add_class("inactive")
        self._file_index = index % len(self._cards)
        card = self._cards[self._file_index]
        card.remove_class("inactive")
        card.add_class("selected")
        path, _body = self._file_data[self._file_index]
        additions, deletions = card.additions, card.deletions
        self.query_one("#diff-path", Static).update(path)
        self.query_one("#diff-file-counter", Static).update(
            f"{self._file_index + 1} of {len(self._cards)} files"
        )
        self.query_one("#diff-total-stats", Static).update(
            Text.assemble(
                (f"+{additions}", "bold " + SYMPHONY_COLORS["string"]),
                ("  ", SYMPHONY_COLORS["muted"]),
                (f"−{deletions}", "bold " + SYMPHONY_COLORS["keyword"]),
            )
        )
        if scroll:
            card.scroll_visible(animate=False, top=True)

    def action_next_file(self) -> None:
        if self._cards:
            self._show_file(self._file_index + 1)

    def action_previous_file(self) -> None:
        if self._cards:
            self._show_file(self._file_index - 1)

    def action_toggle_collapse(self) -> None:
        if self._cards:
            self._cards[self._file_index].toggle_collapsed()


_ACTIVE_MENTION = re.compile(r"(?<!\S)@([^\s@]*)$")


@dataclass(frozen=True)
class FileOption:
    path: str
    description: str


@dataclass(frozen=True)
class _IndexedFile:
    path: str
    name: str
    size: int


class WorkspaceFileIndex:
    """Walk the workspace once, then filter in memory until invalidated.

    The TUI calls ``rebuild`` from a worker thread and filters the last
    finished walk with ``cached_matches`` meanwhile, so a large tree never
    walks on the UI thread. ``matches`` stays synchronous for other callers.
    """

    def __init__(self, workspace: str | Path) -> None:
        self.workspace = Path(workspace).resolve()
        self._entries: tuple[_IndexedFile, ...] | None = None
        self._fresh = False
        self._generation = 0
        self._lock = threading.Lock()

    @property
    def fresh(self) -> bool:
        """True when the last walk finished after the last ``invalidate``."""
        return self._fresh

    def invalidate(self) -> None:
        """Mark the walk stale. The old entries keep serving until a rebuild lands."""
        with self._lock:
            self._generation += 1
            self._fresh = False

    def rebuild(self) -> bool:
        """Walk the workspace; safe off the UI thread. False if invalidated meanwhile."""
        with self._lock:
            generation = self._generation
        entries = _scan_workspace(self.workspace)
        with self._lock:
            self._entries = entries
            self._fresh = generation == self._generation
            return self._fresh

    def matches(self, query: str) -> tuple[FileOption, ...]:
        if not self._fresh:
            self.rebuild()
        return self.cached_matches(query) or ()

    def cached_matches(self, query: str) -> tuple[FileOption, ...] | None:
        """Rank the last finished walk, or ``None`` before the first one."""
        entries = self._entries
        if entries is None:
            return None
        return _rank_files(entries, query)


def active_file_mention(value: str) -> tuple[int, str] | None:
    """Return the active mention's start and query when the cursor is at its end."""
    match = _ACTIVE_MENTION.search(value)
    if match is None:
        return None
    return match.start(), match.group(1)


def complete_file_mention(value: str, path: str) -> tuple[str, int]:
    """Replace the active ``@query`` while preserving the rest of the prompt."""
    active = active_file_mention(value)
    if active is None:
        completed = f"{value}@{path} "
        return completed, len(completed)
    start, _query = active
    completed = f"{value[:start]}@{path} "
    return completed, len(completed)


def file_matches(
    workspace: Path,
    query: str,
    *,
    index: WorkspaceFileIndex | None = None,
) -> tuple[FileOption, ...]:
    """Return gitignore-aware file matches ranked by path relevance."""
    if index is None or index.workspace != Path(workspace).resolve():
        index = WorkspaceFileIndex(workspace)
    return index.matches(query)


def _scan_workspace(workspace: Path) -> tuple[_IndexedFile, ...]:
    entries: list[_IndexedFile] = []
    for root, dirs, filenames in os.walk(workspace):
        root_path = Path(root)
        dirs[:] = [
            name
            for name in dirs
            if name not in DEFAULT_SKIP_DIRS
            and not name.startswith(".")
            and not is_ignored(root_path / name, workspace)
        ]
        for filename in filenames:
            path = root_path / filename
            if filename.startswith(".") or is_ignored(path, workspace):
                continue
            try:
                size = path.stat().st_size
            except OSError:
                size = 0
            entries.append(
                _IndexedFile(path.relative_to(workspace).as_posix(), filename, size)
            )
    return tuple(entries)


def _rank_files(entries: tuple[_IndexedFile, ...], query: str) -> tuple[FileOption, ...]:
    needle = query.strip().lower()
    ranked: list[tuple[tuple[int, int, int, str], FileOption]] = []
    for entry in entries:
        relative_lower = entry.path.lower()
        name_lower = entry.name.lower()
        if needle and needle not in relative_lower:
            continue
        rank = (
            0 if name_lower.startswith(needle) else 1,
            0 if f"/{needle}" in relative_lower else 1,
            len(entry.path),
            relative_lower,
        )
        ranked.append((rank, FileOption(entry.path, _size_label(entry.size))))
    ranked.sort(key=lambda item: item[0])
    return tuple(option for _rank, option in ranked)


def _size_label(size: int) -> str:
    if size < 1024:
        return f"{size} B"
    if size < 1024 * 1024:
        return f"{size / 1024:.1f} KB"
    return f"{size / (1024 * 1024):.1f} MB"


_KIND_TOKENS = {"tui": "type", "run": "string"}


@dataclass
class _Sample:
    cpu_seconds: float | None = None
    sampled_at: float | None = None


class AgentDashboard(ModalBase[None]):
    """Small list of every live Symphony agent and its resource use."""

    CSS = """
    AgentDashboard { align: center middle; background: #000000 60%; }
    #agent-dashboard { width: 90%; height: 70%; border: round $palette-panel-edge-focus; background: $palette-background; }
    """

    def __init__(self, harness: CoreHarness | None = None, jobs=None) -> None:
        super().__init__()
        self.harness = harness
        self.jobs = jobs
        self._samples: dict[int, _Sample] = {}
        self._refresh_worker = None
        self._refresh_generation = 0

    def compose(self):  # type: ignore[no-untyped-def]
        yield OptionList(id="agent-dashboard")

    def on_mount(self) -> None:
        options = self.query_one(OptionList)
        options.border_title = "Agents & background tasks · CPU  RAM  disk · Esc back"
        options.add_option(Option("Loading agents and background tasks…", disabled=True))
        self._schedule_refresh()
        self.set_interval(1, self._schedule_refresh)
        self.query_one(OptionList).focus()

    def _schedule_refresh(self) -> None:
        if not self.is_attached or (self._refresh_worker is not None and not self._refresh_worker.is_finished):
            return
        generation = self._refresh_generation
        self._refresh_worker = self.run_worker(
            lambda: self._collect_and_apply(generation),
            thread=True,
            group="agent-dashboard-refresh",
            exit_on_error=False,
        )

    def _collect_rows(self) -> tuple[list[tuple[Text, str]], dict[int, _Sample]]:
        rows: list[tuple[Text, str]] = []
        records = list_active()
        next_samples: dict[int, _Sample] = {}
        for index, record in enumerate(records):
            row, sample = self._row_with_sample(record)
            next_samples[record.pid] = sample
            rows.append((row, f"process:{index}"))
        if self.harness is not None:
            for record in list(self.harness.child_tasks.values()):
                if record.status not in {"running", "background"} or (record.task is not None and record.task.done()):
                    continue
                kind = "job" if record.status == "background" else "subagent"
                label = record.label.removeprefix("bash:") if kind == "job" else record.label
                row = Text(f"{kind:8} running  ", style=SYMPHONY_COLORS["type"])
                row.append(f"{_clip(label, 70)} · {record.child_id[:8]}")
                if kind == "subagent":
                    activity = record.current_tool or "thinking"
                    row.append(f"\n         {activity}", style=SYMPHONY_COLORS["subtext"])
                elif self.jobs is not None and record.child_id in self.jobs.logs:
                    from coding_agent.tools.bash_jobs import log_tail

                    try:
                        output = log_tail(self.jobs.logs[record.child_id], 1024).strip()
                    except OSError:
                        output = ""
                    row.append(f"\n         {_clip(output, 160) if output else 'No output yet'}", style=SYMPHONY_COLORS["subtext"])
                rows.append((row, f"task:{record.child_id}"))
        return rows, next_samples

    def _apply_rows(self, rows: list[tuple[Text, str]], next_samples: dict[int, _Sample]) -> None:
        if not self.is_attached:
            return
        self._samples = next_samples
        options = self.query_one(OptionList)
        highlighted = options.highlighted
        options.clear_options()
        if not rows:
            options.add_option(Option("No agents are running.", disabled=True))
        else:
            for prompt, option_id in rows:
                options.add_option(Option(prompt, id=option_id))
            options.highlighted = min(highlighted or 0, options.option_count - 1)

    def _collect_and_apply(self, generation: int) -> None:
        rows, next_samples = self._collect_rows()
        if not get_current_worker().is_cancelled and self.is_attached:
            self.app.call_from_thread(self._apply_refresh, generation, rows, next_samples)

    def _apply_refresh(self, generation: int, rows: list[tuple[Text, str]], next_samples: dict[int, _Sample]) -> None:
        if generation == self._refresh_generation:
            self._apply_rows(rows, next_samples)

    def refresh_agents(self) -> None:
        self._refresh_generation += 1
        rows, next_samples = self._collect_rows()
        self._apply_rows(rows, next_samples)

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        option_id = event.option.id or ""
        if not option_id.startswith("task:") or self.harness is None:
            return
        child_id = option_id.removeprefix("task:")
        record = self.harness.child_tasks.get(child_id)
        if record is None:
            return
        if self.jobs is not None and child_id in self.jobs.logs:
            self.app.push_screen(JobLogScreen(record.label.removeprefix("bash:"), self.jobs.logs[child_id]))
        else:
            child = self.app._subagents.get(child_id)
            if child is not None:
                self.app.open_subagent(child)

    def _row_with_sample(self, record: ActiveSession) -> tuple[Text, _Sample]:
        previous = self._samples.get(record.pid, _Sample())
        usage, cpu_seconds, sampled_at = sample_usage(
            record.pid,
            workspace=record.workspace or None,
            previous_cpu_seconds=previous.cpu_seconds,
            previous_at=previous.sampled_at,
        )
        sample = _Sample(cpu_seconds, sampled_at)
        color = SYMPHONY_COLORS[_KIND_TOKENS.get(record.kind, "subtext")]
        label = record.label.strip() or _workspace_name(record.workspace) or record.session_id[:8]
        content = Text(f"{record.kind:4} ", style=color)
        content.append(f"{_clip(label, 24):<24} ")
        content.append(f"{_clip(record.model_id or 'model unset', 24):<24}", style=SYMPHONY_COLORS["muted"])
        content.append(f"  {usage.line()}", style=SYMPHONY_COLORS["subtext"])
        return content, sample

    def _row(self, record: ActiveSession) -> Text:
        content, sample = self._row_with_sample(record)
        self._samples[record.pid] = sample
        return content


class JobLogScreen(ModalBase[None]):
    """Scrollable, bounded live output for a background command."""

    CSS = """
    JobLogScreen { align: center middle; background: #000000 60%; }
    #job-log { width: 90%; height: 70%; border: round $palette-panel-edge-focus; background: $palette-background; }
    """

    def __init__(self, command, path) -> None:
        super().__init__()
        self.command = command
        self.path = path

    def compose(self):
        yield TextArea(read_only=True, id="job-log")

    def on_mount(self) -> None:
        self.query_one(TextArea).border_title = f"{_clip(self.command, 80)} · Esc back"
        self._schedule_refresh()
        self.set_interval(1, self._schedule_refresh)
        self.query_one(TextArea).focus()

    def _schedule_refresh(self) -> None:
        if not self.is_attached:
            return
        self.run_worker(
            self._read_and_apply,
            thread=True,
            exclusive=True,
            group="job-log-refresh",
            exit_on_error=False,
        )

    def _read_log(self) -> str:
        from coding_agent.tools.bash_jobs import log_tail

        try:
            return log_tail(self.path, 65536)
        except OSError as exc:
            return f"Unable to read log: {exc}"

    def _apply_log(self, output: str) -> None:
        if not self.is_attached:
            return
        area = self.query_one(TextArea)
        if area.text != output:
            area.load_text(output)

    def _read_and_apply(self) -> None:
        output = self._read_log()
        if not get_current_worker().is_cancelled and self.is_attached:
            self.app.call_from_thread(self._apply_log, output)

    def refresh_log(self) -> None:
        self._apply_log(self._read_log())


def _workspace_name(workspace: str) -> str:
    return workspace.rstrip("/").rsplit("/", 1)[-1]


def _clip(value: str, limit: int) -> str:
    text = " ".join(value.split())
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…"
