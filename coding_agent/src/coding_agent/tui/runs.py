from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any, Callable, Mapping, Optional

from textual import work
from textual.worker import WorkerCancelled, WorkerFailed

from coding_agent.commands.catalog import effort_label, model_supports_effort
from coding_agent.tui.chrome import (
    SessionChrome,
    TopBar,
    display_workspace_path,
    footer_hint,
    render_footer,
    running_background_tasks,
)
from coding_agent.tui.composer import PromptInput
from coding_agent.tui.transcript import Notice, TranscriptScroll

if TYPE_CHECKING:
    from core_ai.types import Content

    from coding_agent.tui.events import HarnessEvent
    from core_harness import HarnessResult


STREAM_PAINT_INTERVAL_S = 1 / 15


class TurnSurface:

    def _set_status(self, _value: str) -> None:
        hint = footer_hint(
            question_pending=self._pending_question_id is not None,
            metrics=self._ui_state.metrics,
        )
        if self._pending_question_id is not None and not self.query_one("#approval-menu").display:
            hint = "↵ answer   ↑↓ choose   esc cancel"
            if self._question_form is not None:
                complete = self._question_form.reviewing and self._question_form.complete
                hint = "↵ submit   tab switch   esc cancel" if complete else (
                    "↵ next   tab switch   esc cancel"
                )
        self.query_one("#status").update(
            render_footer(
                self._ui_state,
                hint=hint,
                workspace=display_workspace_path(self.workspace),
            ),
            layout=False,
        )
        model_id = self._ui_state.model_id or self.model_id or ""
        shown = (model_id, self._active_effort(model_id))
        if shown != self._topbar_shown:
            self._topbar_shown = shown
            self.query_one("#topbar", TopBar).set_context(self.workspace, model_id, effort=shown[1])

    def _active_effort(self, model_id: str) -> str:
        if self._agent is None or not model_supports_effort(model_id):
            return ""
        return effort_label(model_id, self._agent.harness.reasoning_effort)

    def _schedule_stream_flush(self, callback: Callable[[], None]) -> None:
        self._stream_flush_callback = callback
        if self._stream_flush_timer is not None:
            return

        def _run() -> None:
            self._stream_flush_timer = None
            pending = self._stream_flush_callback
            self._stream_flush_callback = None
            if pending is not None and self.query("#status"):
                pending()

        self._stream_flush_timer = self.set_timer(STREAM_PAINT_INTERVAL_S, _run)

    def reset_session_chrome(self, session: SessionChrome) -> None:
        self._ui_state.restore_session(
            tokens_used=session.tokens_used,
            context_limit=session.context_limit,
            costs=session.costs,
        )
        self._session_artifacts = dict(session.artifacts)
        self.query_one("#topbar", TopBar).set_artifact_count(len(self._session_artifacts))
        self._refresh_background_tasks()
        self.schedule_inputs_refresh()
        self._show_session_title()
        self._set_status("")

    @work(exclusive=False)
    async def load_session_history(self) -> None:
        if self._agent is None:
            return
        from coding_agent.tui.history import load_session_history

        rows = await load_session_history(self._agent, self)
        if rows is None:
            return
        resumed = Notice(f"Resumed session · {self._agent.session_id}")
        await self.query_one("#transcript", TranscriptScroll).restore([*rows, resumed])
        await self.restore_subagents()
        await self.refresh_inputs()
        pending = (await self._agent.harness.inbox.stats()).pending - len(self._pending_inputs)
        if pending:
            noun = "result is" if pending == 1 else "results are"
            self.add_notice(f"{pending} background {noun} waiting · delivered with your next message")

    def _collect_run_events(self, payload: Mapping[str, Any]) -> None:
        if self._agent is None:
            return
        store = self._agent.session_store
        if store is None:
            return
        session_id = str(payload.get("session_id") or self._agent.session_id or "")
        run_id = str(payload.get("run_id") or "")
        if not session_id:
            return

        async def _persist() -> None:
            elapsed = payload.get("elapsed_seconds")
            await store.annotate_run_completed(
                session_id=session_id,
                run_id=run_id,
                completion_verb=str(payload.get("completion_verb") or ""),
                duration=str(payload.get("duration") or ""),
                elapsed_seconds=float(elapsed) if isinstance(elapsed, (int, float)) else None,
            )
            await store.collect_run_events(session_id=session_id, run_id=run_id or None)

        self.run_worker(_persist, exclusive=False, group="collect_run_events")

    def saved_costs(self, session_id: str) -> dict[str, float]:
        if self._agent is None:
            return {}
        session_id = session_id or self._agent.session_id
        return self._agent.session_costs(session_id) if session_id else {}

    def on_harness_event(self, message: HarnessEvent) -> None:
        payload = message.payload or {}
        if message.event_type == "agent_spawned":
            self._on_agent_spawned(payload)
            return
        if message.event_type in {"agent_completed", "agent_failed"}:
            self._on_agent_finished(message.event_type, payload)
            return
        if message.event_type == "question_asked":
            self._notify(approval=True)
        if payload.get("parent_id"):
            self._on_child_event(message.event_type, payload)
            if message.event_type == "question_asked":
                self._show_child_question(payload)
            return
        if message.event_type == "session_title":
            self._apply_session_title(payload)
            return
        if message.event_type in {"run_completed", "run_failed", "run_limit_exceeded"}:
            self._notify(turn_end=True)
        if message.event_type == "run_summary" and payload.get("kind") == "turn_recap":
            if self._busy or self._agent is None or payload.get("session_id") != self._agent.session_id:
                return
        if message.event_type == "question_asked":
            self._show_question(payload)
            return
        if message.event_type == "response_interrupted":
            self._show_continuation(payload)
        if message.event_type == "run_started" and self._opening:
            self._opening = False
            self.show_opening(payload)
        if message.event_type == "message_injected" and payload.get("source") == "user":
            if self._presenter is not None:
                self._presenter.flush_stream_to_log()
            self.show_delivered_input(payload)
            return
        if self._presenter is not None:
            self._presenter.handle(message.event_type, payload)
        if message.event_type in {
            "run_completed",
            "run_failed",
            "run_cancelled",
            "run_limit_exceeded",
            "tool_execution_completed",
            "message_injected",
            "waiting_for_children",
        }:
            self._refresh_background_tasks()
        if message.event_type in {
            "run_completed",
            "run_failed",
            "run_cancelled",
            "run_limit_exceeded",
        }:
            self._collect_run_events(payload)

    def background_task_count(self) -> int:
        if self._agent is None:
            return 0
        return running_background_tasks(self._agent.harness.child_tasks)

    def _show_session_title(self) -> None:
        from coding_agent.agent import CodingAgent

        agent = self._agent
        if isinstance(agent, CodingAgent) and agent.session_store is not None:
            self.set_terminal_title(agent.session_store.session_title(agent.session_id))
            return
        self.set_terminal_title()

    def _apply_session_title(self, payload: Mapping[str, Any]) -> None:
        title = str(payload.get("title") or "").strip()
        if not title or self._agent is None or payload.get("session_id") != self._agent.session_id:
            return
        self.set_terminal_title(title)
        self._thread_options = None

    def _notify(self, *, turn_end: bool = False, approval: bool = False) -> None:
        settings = self.config.notifications
        if settings.sound == "off":
            return
        if (turn_end and settings.on_turn_end) or (approval and settings.on_approval):
            self.ring(settings.sound)

    def _refresh_background_tasks(self) -> None:
        self.query_one("#topbar", TopBar).set_background_tasks(self.background_task_count())

    on_control_plane_event = on_harness_event

    async def run_automatically(self, session_id: str) -> bool:
        agent = self._agent
        if agent is None or session_id != agent.session_id or self._busy or self._pending_question_id is not None:
            return False
        self._begin_turn(None)
        try:
            await self.run_agent(None).wait()
        except (WorkerCancelled, WorkerFailed):
            pass
        return True

    @work(exclusive=True, group="run_agent")
    async def run_agent(self, user_input: Optional[Content]) -> None:
        from core_harness import HarnessCancelled, HarnessLimitExceeded

        generation = self._run_generation
        agent = self._agent
        result = None
        try:
            result = await self._run_agent_turn(user_input)
        except (HarnessCancelled, HarnessLimitExceeded, asyncio.CancelledError):
            if self._presenter is not None:
                self._presenter.flush_stream_to_log()
        except Exception as exc:  # noqa: BLE001
            if self._presenter is not None:
                self._presenter.flush_stream_to_log()
            if self._ui_state.detail != "failed" and self._presenter is not None:
                self._presenter._show_banner("run_failed", {"message": str(exc)})
        finally:
            if generation != self._run_generation:
                return
            child_question_pending = bool(
                self._pending_question_id and self._pending_question_agent_id
            )
            if self._presenter is not None:
                self._ui_state.phase = "paused" if child_question_pending else "idle"
                self._presenter.refresh_chrome()
            self._busy = False
            self.schedule_inputs_refresh()
            if self._reload_queued:
                from coding_agent.tui.commands import reload_project

                self._reload_queued = False
                self.run_worker(reload_project(self), exclusive=False)
            if not child_question_pending:
                self._pending_question_id = None
                self._pending_question_default = ""
                self._question_form = None
            self.sink.reset_cancel()
            prompt = self.query_one("#prompt", PromptInput)
            if not child_question_pending:
                prompt.submit_on_enter = True
                prompt.read_only = False
            prompt.disabled = self._editing_input and not child_question_pending
            self._update_composer_hint()
            prompt.focus()
            if agent is not None and result is not None and result.messages and not child_question_pending:
                def idle() -> bool:
                    return (
                        self._agent is agent and self._run_generation == generation
                        and not self._busy and not self._pending_inputs
                        and self._pending_question_id is None
                    )

                agent.schedule_turn_recap(result, idle=idle)
                agent.schedule_session_title(result, idle=idle)
            if self._agent is not None and not child_question_pending:
                self._agent.harness.inbox.poke()

    async def _run_agent_turn(self, user_input: Optional[Content]) -> HarnessResult:
        assert self._agent is not None
        result = await self._agent.run(user_input)
        return result










