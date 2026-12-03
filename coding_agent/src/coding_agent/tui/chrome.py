"""App chrome: the top bar, the footer status line, the composer overlay, and the terminal title."""
from __future__ import annotations

import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Mapping, Optional

from core_ai.models.pricing import format_cost
from rich.cells import cell_len
from rich.console import Console, ConsoleOptions, Group, RenderResult
from rich.table import Table
from rich.text import Text
from textual import events
from textual.message import Message
from textual.timer import Timer
from textual.widgets import Static

from coding_agent.config.personalities import project_root
from coding_agent.tui.theme import SYMPHONY_COLORS

if TYPE_CHECKING:
    from coding_agent.tui.events import RunMetrics, UiRunState
    from core_harness import ChildTask


CLUSTER_GAP = " " * 4


BRANCH_ICON = "⎇"


def display_workspace_path(workspace: Path, home: Optional[Path] = None) -> str:
    """Render a workspace path with the home directory collapsed to `~`."""
    home = (home or Path.home()).resolve()
    workspace = workspace.resolve()
    if workspace == home:
        return "~"
    try:
        relative = workspace.relative_to(home)
    except ValueError:
        return str(workspace)
    return f"~/{relative.as_posix()}"


def read_git_branch(workspace: Path) -> str:
    """Return the checked-out branch for the repository containing `workspace`."""
    git_dir = _locate_git_dir(workspace.resolve())
    if git_dir is None:
        return ""
    try:
        head = (git_dir / "HEAD").read_text(encoding="utf-8").strip()
    except OSError:
        return ""
    if head.startswith("ref:"):
        return head.removeprefix("ref:").strip().removeprefix("refs/heads/")
    return head[:7]


def read_git_dirty(workspace: Path) -> bool:
    """True when the worktree has uncommitted changes. Never raises.

    ``git status`` walks the worktree, so callers on the UI thread should not
    run this on a short interval. The top bar probes it from a thread worker.
    """
    try:
        probe = subprocess.run(
            ["git", "-C", str(workspace), "status", "--porcelain", "--untracked-files=no"],
            capture_output=True,
            text=True,
            timeout=1.5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return bool(probe.stdout.strip())


def short_model_name(model: str) -> str:
    """Drop the provider prefix so the pill reads like a Claude status line."""
    name = model.split(":", 1)[-1] if model else ""
    return name or model


def _locate_git_dir(start: Path) -> Optional[Path]:
    root = project_root(start)
    if root is None:
        return None
    marker = root / ".git"
    if marker.is_dir():
        return marker
    if not marker.is_file():
        return None
    try:
        pointer = marker.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    if pointer.startswith("gitdir:"):
        target = Path(pointer.removeprefix("gitdir:").strip())
        return target if target.is_absolute() else root / target
    return None


def topbar_text(*, branch: str = "", model: str = "") -> Text:
    """Render branch and model."""
    clusters: list[str] = []
    if branch:
        clusters.append(f"{BRANCH_ICON} {branch}")
    if model:
        clusters.append(short_model_name(model))
    return Text(CLUSTER_GAP.join(clusters), no_wrap=True)


def running_background_tasks(tasks: Mapping[str, ChildTask]) -> int:
    """How many background jobs and subagents are still live."""
    return sum(
        1
        for record in tasks.values()
        if record.status in {"running", "background"} and (record.task is None or not record.task.done())
    )


class TopBar(Static):
    """Header with the branch on the left and the lab mark plus model on the right.

    ``background_tasks`` reports the live background job count; the bar polls it.
    """

    def __init__(self, *args: Any, background_tasks: Callable[[], int], **kwargs: Any) -> None:
        self._background_tasks = background_tasks
        self._branch = ""
        self._dirty = False
        self._model = ""
        self._tasks = 0
        self._artifacts = 0
        self._label = ""
        self._auth = ""
        self._workspace: Optional[Path] = None
        self._branch_timer: Optional[Timer] = None
        self._dirty_timer: Optional[Timer] = None
        self._tasks_timer: Optional[Timer] = None
        self._dirty_probe = False
        super().__init__(*args, **kwargs)

    def on_mount(self) -> None:
        """Poll Git's HEAD so checkouts made outside the TUI appear promptly.

        The branch itself is a tiny HEAD read. The dirty mark needs
        ``git status``, which is slow enough to hitch the UI, so that probe
        runs on a thread and only every couple of seconds.
        """
        self._branch_timer = self.set_interval(0.5, self._refresh_branch)
        self._dirty_timer = self.set_interval(2.0, self._schedule_dirty_probe)
        self._tasks_timer = self.set_interval(0.5, self._refresh_background_tasks)

    def on_unmount(self) -> None:
        if self._branch_timer is not None:
            self._branch_timer.stop()
            self._branch_timer = None
        if self._dirty_timer is not None:
            self._dirty_timer.stop()
            self._dirty_timer = None
        if self._tasks_timer is not None:
            self._tasks_timer.stop()
            self._tasks_timer = None

    def _refresh_background_tasks(self) -> None:
        self.set_background_tasks(self._background_tasks())

    def _refresh_branch(self) -> None:
        if self._workspace is None:
            return
        branch = read_git_branch(self._workspace)
        if branch == self._branch:
            return
        self._branch = branch
        if not branch:
            self._dirty = False
        self.update(self._render_row(max(self.content_size.width, 1)))

    def _schedule_dirty_probe(self) -> None:
        """Start one background dirty check. Skip when the last one is running."""
        if self._workspace is None or not self._branch or self._dirty_probe:
            return
        self._dirty_probe = True
        self.run_worker(
            self._probe_dirty,
            name="git-dirty",
            group="git-dirty",
            exclusive=True,
            thread=True,
            exit_on_error=False,
        )

    def _probe_dirty(self) -> None:
        workspace = self._workspace
        dirty = read_git_dirty(workspace) if workspace is not None else False
        self.app.call_from_thread(self._apply_dirty, dirty)

    def _apply_dirty(self, dirty: bool) -> None:
        self._dirty_probe = False
        if dirty == self._dirty:
            return
        self._dirty = dirty
        self.update(self._render_row(max(self.content_size.width, 1)))

    def set_context(
        self,
        workspace: Path,
        model: str = "",
        *,
        label: str = "",
        auth: str = "",
    ) -> None:
        self._workspace = workspace
        branch = read_git_branch(workspace)
        model = model or ""
        if (
            branch == self._branch
            and model == self._model
            and label == self._label
            and auth == self._auth
        ):
            return
        self._branch = branch
        self._model = model
        self._label = label
        self._auth = auth
        self.update(self._render_row(max(self.content_size.width, 1)))

    def set_background_tasks(self, count: int) -> None:
        """Show ``n Background tasks`` to the left of the model. Hide it at zero."""
        count = max(int(count), 0)
        if count == self._tasks:
            return
        self._tasks = count
        self.update(self._render_row(max(self.content_size.width, 1)))

    def set_artifact_count(self, count: int) -> None:
        count = max(count, 0)
        if count != self._artifacts:
            self._artifacts = count
            self.update(self._render_row(max(self.content_size.width, 1)))

    def on_resize(self, event: events.Resize) -> None:
        """Rebudget the model whenever the terminal changes width.

        This only replaces renderable text. It must not refresh layout: a
        layout refresh from resize re-enters this handler and freezes scroll.
        """
        content_width = max(event.size.width - self.styles.gutter.width, 1)
        self.update(self._render_row(content_width))

    def refresh_theme(self) -> None:
        """Rebuild Rich text after the shared theme palette changes."""
        self.update(self._render_row(max(self.content_size.width, 1)))

    def _branch_text(self) -> Text:
        branch_label = self._branch
        if self._label:
            branch_label = (
                f"{branch_label}  ›  {self._label}" if branch_label else self._label
            )
        left = Text(no_wrap=True, overflow="ellipsis")
        if branch_label:
            left.append(f"{BRANCH_ICON} ", style=f"bold {SYMPHONY_COLORS['number']}")
            left.append(branch_label, style=SYMPHONY_COLORS["foreground"])
            if self._dirty:
                left.append(" *", style=f"bold {SYMPHONY_COLORS['number']}")
        return left

    def _model_text(self, width: int) -> Text:
        model = self._model
        if width >= 48:
            model = short_model_name(model)
        right = Text(no_wrap=True, overflow="ellipsis")
        if self._tasks and width >= 60:
            label = "Background task" if self._tasks == 1 else "Background tasks"
            right.append(f"{self._tasks} {label}", style=SYMPHONY_COLORS["muted"])
        if self._artifacts and width >= 60:
            if right.plain:
                right.append(CLUSTER_GAP)
            label = "artifact" if self._artifacts == 1 else "artifacts"
            right.append(f"{self._artifacts} {label}", style=SYMPHONY_COLORS["muted"])
        if model:
            if right.plain:
                right.append(CLUSTER_GAP)
            right.append(model, style=f"bold {SYMPHONY_COLORS['accent']}")
        return right

    def on_click(self, event: events.Click) -> None:
        """Open the dashboard, artifacts, or model picker for the clicked label."""
        width = self.content_size.width
        model = self._model_text(width).plain
        if self._tasks and width >= 60:
            label = f"{self._tasks} {'Background task' if self._tasks == 1 else 'Background tasks'}"
            index = model.find(label)
            start = width - cell_len(model) + cell_len(model[:index])
            if index >= 0 and start <= event.x < start + cell_len(label):
                event.stop()
                self.app.action_dashboard()
                return
        if self._artifacts and width >= 60:
            label = f"{self._artifacts} {'artifact' if self._artifacts == 1 else 'artifacts'}"
            index = model.find(label)
            start = width - cell_len(model) + cell_len(model[:index])
            if index >= 0 and start <= event.x < start + cell_len(label):
                event.stop()
                self.app.show_artifacts()
                return
        if not self._model or event.x < width - cell_len(short_model_name(self._model)):
            return
        event.stop()
        self.app.show_model_picker()

    def _render_row(self, width: int) -> Table:
        """Text row. Width budgets keep a narrow terminal from cropping the header."""
        row = Table.grid(expand=True, padding=0)
        model = self._model_text(width)
        budget = max(width - 20, 1) if width >= 60 else max(width // 2, 1)
        model_width = min(max(cell_len(model.plain), 1), budget)
        row.add_column(ratio=1, overflow="ellipsis", no_wrap=True)
        row.add_column(
            justify="right",
            overflow="ellipsis",
            no_wrap=True,
            max_width=model_width,
        )
        row.add_row(self._branch_text(), model)
        return row


SEGMENT_SEPARATOR = "   |   "


IDLE_HINT = "esc cancel"


def session_cost_label(metrics: RunMetrics) -> str:
    """The right-hand slot: this session's USD cost, including ``$0.00``."""
    return format_cost(metrics.session_cost)


QUESTION_HINT = "↵ approve   ↑↓ choose   esc deny"


CONTEXT_WARN = 70


CONTEXT_CRITICAL = 85


def footer_hint(*, question_pending: bool, metrics: RunMetrics | None = None) -> str:
    """The footer's last segment: the question keys, else the session cost."""
    if question_pending:
        return QUESTION_HINT
    if metrics is None:
        return format_cost(0)
    return session_cost_label(metrics)


def context_percent(metrics: RunMetrics) -> Optional[int]:
    """Context-window utilisation as a whole percentage, or None when unknown."""
    utilization = metrics.utilization
    if utilization is None and metrics.context_limit:
        if metrics.context_left is not None:
            utilization = 1 - (metrics.context_left / metrics.context_limit)
        else:
            tokens = metrics.tokens_used or metrics.cumulative_tokens or metrics.total_tokens
            utilization = tokens / metrics.context_limit
    if utilization is None:
        return None
    return round(max(0.0, min(utilization, 1.0)) * 100)


def footer_segments(state: UiRunState, *, hint: str) -> tuple[str, ...]:
    """Return the context label, meter, and keyboard hint in display order."""
    metrics = state.metrics
    percent = context_percent(metrics)
    label = f"{percent}% context" if percent is not None else "context unknown"
    right = session_cost_label(metrics) if hint == IDLE_HINT else hint
    return (label, _context_count(metrics), right)


def _context_count(metrics: RunMetrics) -> str:
    tokens = metrics.tokens_used or metrics.total_tokens or metrics.cumulative_tokens
    if metrics.context_limit is not None:
        return f"{tokens:,}/{metrics.context_limit:,}"
    return f"{tokens:,}" if tokens else "—"


def context_bar(state: UiRunState, *, width: int = 18) -> Text:
    """Render a heavier left-to-right context meter followed by token counts.

    The meter deliberately sits between the context label and its count: the
    label is its anchor on the left, while the count anchors the right edge of
    this small cluster. Full block glyphs make the one-line meter read more
    clearly than the previous thin box-drawing line.
    """
    metrics = state.metrics
    percent = context_percent(metrics) or 0
    filled = round(max(0, min(percent, 100)) * width / 100)
    tokens = metrics.tokens_used or metrics.total_tokens or metrics.cumulative_tokens
    limit = metrics.context_limit
    count = f"{tokens:,}/{limit:,}" if limit is not None else f"{tokens:,}"
    result = Text()
    # Usage fills from left to right. The glyph run is unchanged; only the
    # fill color steps from accent to warning to critical as the window fills.
    if percent >= CONTEXT_CRITICAL:
        fill = SYMPHONY_COLORS["keyword"]
    elif percent >= CONTEXT_WARN:
        fill = SYMPHONY_COLORS["number"]
    else:
        fill = SYMPHONY_COLORS["accent"]
    result.append("█" * filled, style=fill)
    result.append("░" * (width - filled), style=SYMPHONY_COLORS["muted_dim"])
    result.append(f" {count}")
    return result


def phase_label(state: UiRunState) -> str:
    """Quiet left-hand activity word; empty while idle so the footer stays clean."""
    if state.phase == "idle":
        return ""
    labels = {
        "thinking": "thinking",
        "streaming": "streaming",
        "tool": "tool",
        "paused": "paused",
    }
    return labels.get(state.phase, "working")


def _phase_style(phase: str) -> str:
    if phase == "paused":
        return f"bold {SYMPHONY_COLORS['keyword']}"
    if phase == "tool":
        return f"bold {SYMPHONY_COLORS['number']}"
    if phase == "thinking":
        return f"bold {SYMPHONY_COLORS['function']}"
    return f"bold {SYMPHONY_COLORS['string']}"


@dataclass(frozen=True)
class ResponsiveFooter:
    """Rich renderable which preserves useful footer content as width changes."""

    state: UiRunState
    hint: str
    workspace: str = ""

    def __rich_console__(
        self,
        _console: Console,
        options: ConsoleOptions,
    ) -> RenderResult:
        yield self._table(max(options.max_width, 1))

    def _usage(self, *, meter: bool, count: bool) -> Text:
        percent = context_percent(self.state.metrics)
        label = f"{percent}% context" if percent is not None else "context unknown"
        usage = Text(label, style=SYMPHONY_COLORS["foreground"], no_wrap=True)
        if meter and percent is not None:
            usage.append(SEGMENT_SEPARATOR, style=SYMPHONY_COLORS["edge"])
            usage.append_text(context_bar(self.state))
        elif count and percent is not None:
            usage.append(" ")
            usage.append(_context_count(self.state.metrics))
        return usage

    def _table(self, width: int) -> Table:
        # The keyboard hint and context label are the two invariant pieces.
        # Add the count, meter, activity and path only when each fits without
        # forcing Rich to turn the invariant pieces into unreadable fragments.
        label = self._usage(meter=False, count=False)
        counted = self._usage(meter=False, count=True)
        metered = self._usage(meter=True, count=True)
        gap = 3
        available = max(width - len(self.hint) - gap, 1)
        usage = metered if len(metered.plain) <= available else counted
        if len(usage.plain) > available:
            usage = label

        prefix = Text(no_wrap=True)
        phase = phase_label(self.state)
        # Phase and path are leftovers. They must not steal width from the
        # context meter, or a live run drops the progress bar.
        phase_cost = (len(phase) + 3) if phase else 0
        remaining = available - len(usage.plain) - len(SEGMENT_SEPARATOR) - phase_cost
        if phase and remaining >= 0:
            prefix.append(phase, style=_phase_style(self.state.phase))
        if self.workspace and remaining >= 8:
            if prefix.plain:
                prefix.append(SEGMENT_SEPARATOR, style=SYMPHONY_COLORS["edge"])
            prefix.append(self.workspace, style=SYMPHONY_COLORS["muted"])

        table = Table.grid(expand=True, padding=0)
        if prefix.plain:
            table.add_column(ratio=1, overflow="ellipsis", no_wrap=True)
            table.add_column(no_wrap=True)
            table.add_column(no_wrap=True)
        else:
            table.add_column(ratio=1, overflow="ellipsis", no_wrap=True)
        table.add_column(justify="right", overflow="ellipsis", no_wrap=True)
        right = Text(
            f"{gap * ' '}{self.hint}",
            style=SYMPHONY_COLORS["subtext"],
            overflow="ellipsis",
            no_wrap=True,
        )
        if prefix.plain:
            separator = Text(SEGMENT_SEPARATOR, style=SYMPHONY_COLORS["edge"])
            table.add_row(prefix, separator, usage, right)
        else:
            table.add_row(usage, right)
        return table


def render_footer(
    state: UiRunState,
    *,
    hint: str,
    workspace: str = "",
) -> ResponsiveFooter:
    """Render a footer that adapts its detail to the available terminal width."""
    if hint == IDLE_HINT:
        hint = session_cost_label(state.metrics)
    return ResponsiveFooter(state=state, hint=hint, workspace=workspace)


DEFAULT_HINT = "Press ctrl+q to quit the app"


def update_banner(event_type: str, payload: Optional[dict] = None) -> tuple[str, str] | None:
    """Build the composer banner for one harness or UI event.

    This is the same banner a model switch uses. ``None`` means the event
    does not belong above the composer. The second string is the hint line.
    """
    payload = payload or {}
    if event_type == "run_failed":
        message = str(payload.get("message") or payload.get("error") or "").strip() or "The run failed."
        lowered = message.lower()
        if "bad_record_mac" in lowered or "bad record mac" in lowered:
            message = "SSL connection failed · bad record mac. Try the turn again."
        elif "ssl" in lowered or "certificate" in lowered:
            message = f"SSL connection failed · {message}"
        return message, DEFAULT_HINT
    if event_type == "run_cancelled":
        reason = str(payload.get("reason") or "Cancelled").replace("_", " ")
        return reason[:1].upper() + reason[1:], "esc already pressed"
    if event_type == "run_limit_exceeded":
        limit = payload.get("limit") or "run limit"
        message = str(payload.get("message") or f"Harness exceeded {limit}")
        return message, DEFAULT_HINT
    if event_type == "cancelling":
        return "Cancelling…", "esc already pressed"
    if event_type in {"model_changed", "effort_changed", "mode_changed", "personality_changed", "reloaded"}:
        text = str(payload.get("text") or "").strip()
        return (text, DEFAULT_HINT) if text else None
    return None


class StatusBar(Static):
    """The footer. Clicking the cost figure asks the app for the per-model breakdown."""

    class CostBreakdownRequested(Message):
        """The cost figure was clicked."""

    def on_click(self, event: events.Click) -> None:
        hint = self._hint_text()
        if not hint.startswith("$"):
            return
        # The figure is the last segment. A click on the context meter, which
        # ends well before the right edge, is not it.
        if event.x < self.content_size.width - len(hint) - 4:
            return
        event.stop()
        self.post_message(self.CostBreakdownRequested())

    def _hint_text(self) -> str:
        renderable = self.content
        return renderable.hint if isinstance(renderable, ResponsiveFooter) else ""


class ComposerOverlay(Static):
    """A short banner above the composer. It does not cover the transcript.

    A sticky banner stays until the next ``show``. Transient ones hide themselves.
    """

    def __init__(self) -> None:
        super().__init__(id="composer-overlay")
        self.title = ""
        self.hint = DEFAULT_HINT
        self._hide_timer: Optional[object] = None
        self.display = False
        # A status card, not a control. Showing it must not steal the composer.
        self.can_focus = False

    def show(
        self,
        title: str,
        hint: str = DEFAULT_HINT,
        *,
        seconds: float = 3.2,
        sticky: bool = False,
    ) -> None:
        """Replace the banner. ``sticky`` keeps it until the next show."""
        self.title = title
        self.hint = hint
        body = Group(
            Text(title, style=f"bold {SYMPHONY_COLORS['string']}"),
            Text.from_markup(self._hint_markup(hint), style=SYMPHONY_COLORS["foreground"]),
        )
        self.update(body)
        self.display = True
        if self._hide_timer is not None:
            self._hide_timer.stop()
            self._hide_timer = None
        if not sticky:
            self._hide_timer = self.set_timer(seconds, self.hide)

    def hide(self) -> None:
        self.display = False
        self.title = ""
        self.hint = DEFAULT_HINT
        if self._hide_timer is not None:
            self._hide_timer.stop()
            self._hide_timer = None

    @staticmethod
    def _hint_markup(hint: str) -> str:
        """Emphasize the first ctrl+key chord in the hint line."""
        lowered = hint.lower()
        marker = "ctrl+"
        index = lowered.find(marker)
        if index < 0:
            return hint
        end = index + len(marker)
        while end < len(hint) and hint[end].isalnum():
            end += 1
        return f"{hint[:index]}[b]{hint[index:end]}[/b]{hint[end:]}"


ArtifactEntry = tuple[str, str, Path]


def artifact_key(path: Path) -> Path:
    """The artifact's own folder, so every version of it counts once.

    Stored paths are ``artifacts/<id>/v<version>/<entry>``, possibly nested.
    """
    version_dir = next(
        (
            parent
            for parent in path.parents
            if parent.name.startswith("v")
            and parent.name[1:].isdigit()
            and parent.parent.parent.name == "artifacts"
        ),
        None,
    )
    return version_dir.parent if version_dir is not None else path


@dataclass(frozen=True)
class SessionChrome:
    """Context usage, spend and artifacts for one session.

    ``/new`` passes a fresh one (only the model's context limit); resume passes
    what the stored session holds. ``reset_session_chrome`` applies it to the
    top bar and footer in one step, so the two cannot show different sessions.
    """

    context_limit: Optional[int] = None
    tokens_used: int = 0
    costs: Mapping[str, float] = field(default_factory=dict)
    artifacts: Mapping[Path, ArtifactEntry] = field(default_factory=dict)


PUSH_TITLE = "\x1b[22;0t"


SET_TITLE = "\x1b]0;Symphony\x07"


POP_TITLE = "\x1b[23;0t"


class TerminalTitleSurface:
    """App mixin: push the current title and set ours on mount, pop it on exit.

    Textual runs every ``on_mount``/``on_unmount`` along the class hierarchy,
    so these add to the app's own handlers. They write through the driver, the
    same path Textual uses for clipboard and cursor-shape sequences.
    """

    def on_mount(self) -> None:
        if self._driver is not None:
            self._driver.write(PUSH_TITLE + SET_TITLE)

    def on_unmount(self) -> None:
        if self._driver is not None:
            self._driver.write(POP_TITLE)
