"""Subagent transcript inspection and subagent task list modal screens."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Mapping, Optional

from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding
from textual.widgets import OptionList, Static
from textual.widgets.option_list import Option

from coding_agent.config.catalog import effort_label
from coding_agent.config.credentials import OFFLINE_HINT
from coding_agent.tui.base import ModalBase, dismiss_overlay
from coding_agent.tui.chrome import ComposerOverlay, TopBar, display_workspace_path, render_footer
from coding_agent.tui.composer import Composer, PromptInput
from coding_agent.tui.events import EventPresenter
from coding_agent.tui.images import build_user_content
from coding_agent.tui.state import UiRunState
from coding_agent.tui.subagent_record import SubagentRecord
from coding_agent.tui.theme import APP_CSS
from coding_agent.tui.transcript import TranscriptScroll, UserMessage
from coding_agent.tui.transcript.surface import TranscriptSurface

if TYPE_CHECKING:
    from coding_agent.runtime.children import ChildThread


class SubagentScreen(TranscriptSurface, ModalBase[None]):

    CSS = APP_CSS + """
    SubagentScreen { border: round #484F58; }
    #child-heading { height: 2; padding: 0 $space-gutter; color: #a2adb8; }
    #child-back { height: 1; padding: 0 $space-gutter; color: #737373; }
    """
    BINDINGS = [
        Binding("escape", "close_modal", "Back to parent", show=False, priority=True),
        Binding("q", "close_modal", "Back to parent", show=False),
        Binding("ctrl+x", "stop_child", "Stop child", show=False, priority=True),
        Binding("f", "fork_child", "Fork into a new conversation", show=False),
    ]

    def __init__(self, record: SubagentRecord | None = None, workspace: Any = None,
                 *, background_tasks: Callable[[], int], subagents: Mapping[str, SubagentRecord],
                 child_id: str = "", parent_id: str = "") -> None:
        super().__init__()
        self._background_tasks = background_tasks
        self._app_subagents = subagents
        self.record = record
        self.child_id = child_id or (record.agent_id if record else "")
        self.parent_id = parent_id or (record.parent_id if record else "")
        self.workspace = Path(workspace or ".").resolve()
        self._thinking = self._process = self._assistant = self._reasoning = None
        self._tools = {}
        self._tool_groups = {}
        self._open_tool_group = None
        self._subagents = {}
        self._session_artifacts = {}
        self._busy = True
        self._event_cursor = 0
        self._ready = False
        self._stream_flush_timer = None
        self._tick_timer = None
        self._thread: Optional[ChildThread] = None
        self._ui_state = UiRunState()
        self._presenter = EventPresenter(
            state=self._ui_state, view=self, set_status=self._set_status,
            workspace=str(self.workspace), schedule_flush=self._schedule_stream_flush,
        )

    def compose(self) -> ComposeResult:
        yield TopBar(id="topbar", background_tasks=self._background_tasks)
        yield Static(id="child-heading", markup=False)
        yield TranscriptScroll(id="transcript")
        yield ComposerOverlay()
        yield Composer(id="composer", menus=None)
        yield Static(id="child-back")
        yield Static(id="status")

    async def on_mount(self) -> None:
        self._show_thread(None)
        if self.record is None:
            self.record = self._app_subagents.get(self.child_id)
        if self.record is None or self.record.parent_id != self.parent_id:
            self.add_notice("Child session not found for this parent.", "error")
            return
        self._mount_transcript(UserMessage(self.record.prompt or "Child task"))
        self._ready = True
        self.refresh_record()
        await self.refresh_thread()
        if self._thread is None or self._thread.can_reply:
            self._tick_timer = self.set_interval(1, self._tick)

    async def _tick(self) -> None:
        self.refresh_record()
        await self.refresh_thread()
        if self._thread is not None and not self._thread.can_reply and self._tick_timer is not None:
            self._tick_timer.stop()
            self._tick_timer = None

    async def refresh_thread(self) -> None:
        agent = self.app._agent
        thread = None
        if agent is not None:
            from coding_agent.runtime.children import UnknownChild

            try:
                thread = await agent.child_thread(self.child_id)
            except UnknownChild:
                thread = None
        self._show_thread(thread)

    def _show_thread(self, thread: Optional[ChildThread]) -> None:
        if not self.is_attached:
            return
        changed = thread != self._thread
        self._thread = thread
        composer = self.query_one("#composer", Composer)
        prompt = self.query_one("#prompt", PromptInput)
        can_reply = thread is not None and thread.can_reply
        if composer.display != can_reply:
            composer.display = can_reply
        if can_reply and changed:
            prompt.focus()
        elif not can_reply and prompt.has_focus:
            self.set_focus(None)
        if thread is None:
            hint = "Esc back"
        elif thread.can_reply:
            hint = "Enter sends · Esc back · Ctrl+X stop child"
        elif thread.can_fork:
            hint = "Finished · F fork into a new conversation · Esc back"
        else:
            hint = f"{thread.status.capitalize()} · Esc back"
        self.query_one("#child-back", Static).update(hint)
        if changed:
            self.refresh_bindings()

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        if action == "fork_child":
            return self._thread is not None and self._thread.can_fork
        return True

    def invalidate_workspace_caches(self) -> None:
        self.app.invalidate_workspace_caches()

    def add_update(self, text: str, hint: str = "", *, sticky: bool = False) -> None:
        from coding_agent.tui.chrome import DEFAULT_HINT

        self.query_one("#composer-overlay", ComposerOverlay).show(
            text, hint or DEFAULT_HINT, sticky=sticky
        )

    def _schedule_stream_flush(self, callback: Callable[[], None]) -> None:
        self._stream_flush_callback = callback
        if self._stream_flush_timer is not None:
            return

        def flush() -> None:
            self._stream_flush_timer = None
            pending = self._stream_flush_callback
            self._stream_flush_callback = None
            if pending is not None:
                pending()

        self._stream_flush_timer = self.set_timer(1 / 15, flush)

    def on_unmount(self) -> None:
        if self._tick_timer is not None:
            self._tick_timer.stop()
            self._tick_timer = None
        if self._stream_flush_timer is not None:
            self._stream_flush_timer.stop()
            self._stream_flush_timer = None

    def _set_status(self, _value: str = "") -> None:
        self.query_one("#status", Static).update(render_footer(
            self._ui_state, hint="esc back", workspace=display_workspace_path(self.workspace),
        ), layout=False)

    async def on_prompt_input_submitted(self, event: PromptInput.Submitted) -> None:
        event.stop()
        prompt = event.input
        text = prompt.expanded_value(prompt.text).strip()
        if not text:
            return
        agent = self.app._agent
        if agent is None:
            self.add_notice(OFFLINE_HINT, "error")
            return
        from coding_agent.runtime.children import ChildFinished, UnknownChild

        try:
            await agent.message_child(self.child_id, build_user_content(text, prompt.images))
        except (ChildFinished, UnknownChild) as exc:
            self.add_notice(str(exc), "warning")
            await self.refresh_thread()
            return
        self._mount_transcript(UserMessage(
            text, pasted_chunks=prompt.take_pasted_chunks(), images=prompt.take_images(),
        ))
        prompt.load_text("")

    def action_fork_child(self) -> None:
        agent = self.app._agent
        thread = self._thread
        if agent is None or thread is None or not thread.can_fork:
            return
        from coding_agent.tui.commands import fork_into

        app = self.app
        dismiss_overlay(self)
        app.call_after_refresh(fork_into, app, lambda: agent.fork_child(thread.child_id))

    async def action_stop_child(self) -> None:
        await self.app.cancel_subagent(self.child_id)

    def refresh_record(self) -> None:
        record = self.record
        if record is None or not self._ready:
            return
        self.query_one("#topbar", TopBar).set_context(
            self.workspace,
            record.model_id,
            effort=effort_label(record.model_id, record.config.get("reasoning_effort")),
            label=record.label,
        )

        runtime = None
        agent = self.app._agent
        if agent is not None:
            runtime = agent.harness.child_tasks.get(record.agent_id)
        status = runtime.snapshot() if runtime is not None else {}
        detail = f" · {status.get('elapsed_seconds', 0)}s · {status.get('current_tool') or 'idle'}" if status else ""
        if status.get("stalled"):
            detail += " · no output for 120s"
        self.query_one("#child-heading", Static).update(
            f"{record.label} · {record.status} · {record.model_id}{detail}\n"
            f"child {record.agent_id[:8]} ← parent {record.parent_id[:8]}"
        )
        for event_type, payload in record.events[self._event_cursor:]:
            self._event_cursor += 1
            if event_type in {"agent_spawned", "agent_completed", "agent_failed"}:
                continue
            if event_type == "run_started" and self._process is not None and self._process.completed:
                self._thinking = self._process = self._assistant = self._reasoning = None
                self._mount_transcript(UserMessage(str(payload.get("prompt") or "Continued child task")))
            if event_type == "question_asked":
                self.add_notice("Waiting for an answer in the parent session.")
                continue
            self._presenter.handle(event_type, payload)
        self._presenter.flush_stream_paints()
        if record.status != "running":
            if self._assistant is None and record.output_text:
                self.set_assistant(record.output_text)
            self.finish_assistant()
            self.finish_reasoning()
            if self._process is None or not self._process.completed:
                self.finish_process(f"Child {record.status}")
            self._ui_state.phase = "idle"
            self._busy = False
        self._set_status()


class SubagentTasksScreen(ModalBase[None]):

    CSS = """
    SubagentTasksScreen { align: center middle; background: #000000 60%; }
    #subagent-tasks { width: 90%; height: 70%; border: round #484F58; background: #0A0A0A; }
    """

    def __init__(self, subagents: Mapping[str, SubagentRecord]) -> None:
        super().__init__()
        self._subagents = subagents

    def compose(self):
        yield OptionList(id="subagent-tasks")

    def on_mount(self) -> None:
        self.query_one(OptionList).border_title = "Subagents · Enter inspect · Esc back"
        self.refresh_tasks()
        self.query_one(OptionList).focus()

    def refresh_tasks(self) -> None:
        options = self.query_one(OptionList)
        highlighted = options.highlighted
        options.clear_options()
        records = list(self._subagents.values())
        for record in records:
            color = {"running": "#d7a84b", "completed": "#72a57a"}.get(record.status, "#d66b73")
            label = Text(f"{record.status:12} ", style=color)
            label.append(f"{record.label} · {record.model_id} · {record.agent_id[:8]}")
            options.add_option(Option(label, id=record.agent_id))
        if not records:
            options.add_option(Option("No child sessions yet.", disabled=True))
        else:
            options.highlighted = min(highlighted or 0, len(records) - 1)

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        record = self._subagents.get(event.option.id)
        if record is not None:
            dismiss_overlay(self)
            self.app.call_after_refresh(self.app.open_subagent, record)


__all__ = ["SubagentScreen", "SubagentTasksScreen"]
