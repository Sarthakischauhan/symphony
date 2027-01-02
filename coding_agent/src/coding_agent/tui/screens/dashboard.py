from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from rich.text import Text
from textual.widgets import OptionList, TextArea
from textual.widgets.option_list import Option
from textual.worker import get_current_worker

from coding_agent.storage.active_sessions import ActiveSession, list_active
from coding_agent.system.usage import sample_usage
from coding_agent.tui.base import ModalBase, loading_skeleton
from coding_agent.tui.theme import SYMPHONY_COLORS

if TYPE_CHECKING:
    from core_harness import CoreHarness


_KIND_TOKENS = {"tui": "type", "run": "string"}


@dataclass
class _Sample:
    cpu_seconds: float | None = None
    sampled_at: float | None = None


class AgentDashboard(ModalBase[None]):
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
        self._refresh_timer = None

    def compose(self):  # type: ignore[no-untyped-def]
        yield OptionList(Option(loading_skeleton("Loading agents and background tasks…"), disabled=True), id="agent-dashboard")

    def on_mount(self) -> None:
        self.query_one(OptionList).border_title = "Agents & background tasks · CPU  RAM  disk · Esc back"
        self._schedule_refresh()
        self._refresh_timer = self.set_interval(1, self._schedule_refresh)
        self.query_one(OptionList).focus()

    def on_unmount(self) -> None:
        if self._refresh_timer is not None:
            self._refresh_timer.stop()
            self._refresh_timer = None

    def _schedule_refresh(self) -> None:
        if not self.is_attached or (self._refresh_worker is not None and not self._refresh_worker.is_finished):
            return
        self._refresh_worker = self.run_worker(
            self._collect_and_apply,
            thread=True,
            group="agent-dashboard-refresh",
            exit_on_error=False,
        )

    def _collect_rows(self) -> tuple[list[tuple[Text, str]], dict[int, _Sample]]:
        rows: list[tuple[Text, str]] = []
        records = list_active()
        next_samples: dict[int, _Sample] = {}
        for record in records:
            row, sample = self._row_with_sample(record)
            next_samples[record.pid] = sample
            rows.append((row, str(record.pid)))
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
                    from coding_agent.tools.support.bash_jobs import log_tail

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

    def _show_refresh_error(self) -> None:
        if self.is_attached:
            options = self.query_one(OptionList)
            options.clear_options()
            options.add_option(Option("Unable to load agents and background tasks; retrying…", disabled=True))

    def _collect_and_apply(self) -> None:
        try:
            rows, next_samples = self._collect_rows()
        except Exception:
            if not get_current_worker().is_cancelled and self.is_attached:
                self.app.call_from_thread(self._show_refresh_error)
            return
        if not get_current_worker().is_cancelled and self.is_attached:
            self.app.call_from_thread(self._apply_rows, rows, next_samples)

    def refresh_agents(self) -> None:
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
    CSS = """
    JobLogScreen { align: center middle; background: #000000 60%; }
    #job-log { width: 90%; height: 70%; border: round $palette-panel-edge-focus; background: $palette-background; }
    """

    def __init__(self, command, path) -> None:
        super().__init__()
        self.command = command
        self.path = path
        self._refresh_timer = None

    def compose(self):
        yield TextArea(read_only=True, id="job-log")

    def on_mount(self) -> None:
        self.query_one(TextArea).border_title = f"{_clip(self.command, 80)} · Esc back"
        self._schedule_refresh()
        self._refresh_timer = self.set_interval(1, self._schedule_refresh)
        self.query_one(TextArea).focus()

    def on_unmount(self) -> None:
        if self._refresh_timer is not None:
            self._refresh_timer.stop()
            self._refresh_timer = None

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
        from coding_agent.tools.support.bash_jobs import log_tail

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
