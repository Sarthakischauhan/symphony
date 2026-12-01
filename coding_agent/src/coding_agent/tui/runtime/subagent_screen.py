"""Full-screen child transcript, with the main composer while the child runs."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable, Mapping, Optional

from textual.app import ComposeResult
from textual.binding import Binding
from textual.widgets import Static

from coding_agent.child_threads import ChildFinished, ChildThread, UnknownChild
from coding_agent.config.credentials import OFFLINE_HINT
from coding_agent.tui.chrome import TopBar, render_footer, display_workspace_path
from coding_agent.tui.composer.input import Composer, PromptInput
from coding_agent.tui.runtime.events import EventPresenter
from coding_agent.tui.runtime.state import UiRunState
from coding_agent.tui.runtime.subagent_record import SubagentRecord
from coding_agent.tui.screens.modal import ModalBase, dismiss_overlay
from coding_agent.tui.theme import APP_CSS
from coding_agent.tui.tools.images import build_user_content
from coding_agent.tui.transcript import (
    UserMessage,
    TranscriptScroll,
    TranscriptSurface,
)


class SubagentScreen(TranscriptSurface, ModalBase[None]):
    """Full-screen child transcript using the parent session's visual language."""

    # Use the same chrome and transcript surface as the parent app.  This is
    # intentionally not a second, legacy subagent layout: the child prompt is
    # the first user message and the child run uses the normal process cards.
    CSS = APP_CSS + """
    SubagentScreen { border: round #484F58; }
    #child-heading { height: 2; padding: 0 $space-gutter; color: #a2adb8; }
    #child-back { height: 1; padding: 0 $space-gutter; color: #737373; }
    """
    # ``q`` and ``f`` are not priority bindings: typed into the composer they are text.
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
        self._thread: Optional[ChildThread] = None
        self._ui_state = UiRunState()
        self._presenter = EventPresenter(
            state=self._ui_state, view=self, set_status=self._set_status,
            workspace=str(self.workspace), schedule_flush=self._schedule_stream_flush,
            compaction_update=lambda text: self.add_notice(text, "success"),
        )

    def compose(self) -> ComposeResult:
        yield TopBar(id="topbar", background_tasks=self._background_tasks)
        yield Static(id="child-heading", markup=False)
        yield TranscriptScroll(id="transcript")
        # The main screen's composer, without its slash and question menus.
        yield Composer(id="composer", menus=None, voice_active=lambda: False)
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
        self.set_interval(1, self._tick)

    async def _tick(self) -> None:
        self.refresh_record()
        await self.refresh_thread()

    async def refresh_thread(self) -> None:
        """Show the composer and the fork key from what the agent reports."""
        agent = self.app._agent
        thread = None
        if agent is not None:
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
            # Keys must reach the screen's bindings, not a hidden editor.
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

    def add_update(self, text: str, hint: str = "") -> None:
        """The child transcript has no composer banner, so banners and toasts are dropped."""

    def _schedule_stream_flush(self, callback: Any) -> None:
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
        if self._stream_flush_timer is not None:
            self._stream_flush_timer.stop()

    def _set_status(self, _value: str = "") -> None:
        self.query_one("#status", Static).update(render_footer(
            self._ui_state, hint="esc back", workspace=display_workspace_path(self.workspace),
        ), layout=False)

    async def on_prompt_input_submitted(self, event: PromptInput.Submitted) -> None:
        """Send a reply into the running child; a finished child is never restarted."""
        event.stop()
        prompt = event.input
        text = prompt.expanded_value(prompt.text).strip()
        if not text:
            return
        agent = self.app._agent
        if agent is None:
            self.add_notice(OFFLINE_HINT, "error")
            return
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
        """Fork the finished child and open the copy as a normal conversation, as ``/fork`` does."""
        agent = self.app._agent
        thread = self._thread
        if agent is None or thread is None or not thread.can_fork:
            return
        # The commands module imports the TUI screens, this one included.
        from coding_agent.tui.commands.manager import BUSY_SWITCH_NOTICE, fork_into

        app = self.app
        if app._busy:
            self.add_notice(BUSY_SWITCH_NOTICE, "warning")
            return

        dismiss_overlay(self)
        app.call_after_refresh(fork_into, app, lambda: agent.fork_child(thread.child_id))

    async def action_stop_child(self) -> None:
        await self.app.cancel_subagent(self.child_id)

    def refresh_record(self) -> None:
        """Synchronize live child state into the nested transcript."""
        record = self.record
        if record is None or not self._ready:
            return
        self.query_one("#topbar", TopBar).set_context(
            self.workspace,
            record.model_id,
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
        # Child events may arrive in a burst while the parent screen is also
        # being refreshed.  Do not leave the child's final buffered delta
        # waiting on a scheduler tick; the child view must reflect the record
        # immediately after its refresh.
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
