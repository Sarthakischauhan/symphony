"""App mixins for running turns: the exclusive agent-turn worker, harness event routing, and subagent child views."""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping, Optional
from typing import TYPE_CHECKING
import asyncio
import json

from rich.text import Text
from textual import work
from textual.binding import Binding
from textual.widgets import Static, OptionList, Input
from textual.widgets.option_list import Option

from coding_agent.addons.persistence.collection import is_collected
from coding_agent.tui.chrome import SessionChrome
from coding_agent.tui.chrome import TopBar
from coding_agent.tui.chrome import display_workspace_path
from coding_agent.tui.chrome import running_background_tasks
from coding_agent.tui.chrome import footer_hint, render_footer
from coding_agent.tui.composer.input import PromptInput
from coding_agent.tui.events import UiRunState
from coding_agent.tui.screens.modal import ModalBase
from coding_agent.tui.theme import APP_CSS
from coding_agent.tui.tools.calls import BashToolHeader, ToolCallWidget
from coding_agent.tui.transcript.messages import UserMessage
from coding_agent.tui.transcript.messages import clip_text, compact_json, preview_text
from coding_agent.tui.transcript.scroll import TranscriptScroll
from coding_agent.tui.transcript.surface import TranscriptSurface

if TYPE_CHECKING:
    from coding_agent.tui.events import HarnessEvent
    from core_ai.types import Content
    from core_harness import HarnessResult


STREAM_PAINT_INTERVAL_S = 1 / 15


class TurnSurface:
    """Harness event routing and the exclusive agent-turn worker."""

    def _set_status(self, _value: str) -> None:
        """Repaint the footer from run state; the header only when the model changes.

        Usage events refresh this often. Re-reading git and rebuilding the
        top bar on every token made the composer stutter during a live run.
        """
        hint = footer_hint(
            question_pending=self._pending_question_id is not None,
            metrics=self._ui_state.metrics,
        )
        if self._pending_question_id is not None and not self.query_one("#approval-menu").display:
            hint = "↵ answer   ↑↓ choose   esc cancel"
        self.query_one("#status").update(
            render_footer(
                self._ui_state,
                hint=hint,
                workspace=display_workspace_path(self.workspace),
            ),
            # The footer has fixed width/height; metrics only change its paint.
            layout=False,
        )
        model_id = self._ui_state.model_id or self.model_id or ""
        if model_id != self._topbar_model:
            self._topbar_model = model_id
            self.query_one("#topbar", TopBar).set_context(self.workspace, model_id)

    def _schedule_stream_flush(self, callback: Callable[[], None]) -> None:
        """Coalesce stream paints to keep Markdown/widget work bounded."""
        # A structural event can drain paints before this timer fires. Keep
        # the newest generation's callback rather than stranding its updates.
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
        """Show one session's usage, spend, artifacts and background tasks in the bars.

        The one path for ``/new`` and resume: the footer reads the run state this
        replaces, the top bar gets the artifact and task counts, and both repaint here.
        """
        self._ui_state.restore_session(
            tokens_used=session.tokens_used,
            context_limit=session.context_limit,
            costs=session.costs,
        )
        self._session_artifacts = dict(session.artifacts)
        self.query_one("#topbar", TopBar).set_artifact_count(len(self._session_artifacts))
        self._refresh_background_tasks()
        self._set_status("")

    @work(exclusive=False)
    async def load_session_history(self) -> None:
        if self._agent is None:
            return
        from coding_agent.tui.screens.history import load_session_history

        older_slices = await load_session_history(self._agent, self)
        # The loader has painted the newest turn. Add the rest in one update
        # so Textual does not repaint an intermediate transcript for every turn.
        if older_slices:
            with self.batch_update():
                for older in older_slices:
                    self.prepend_transcript_batch(older)
                self.finalize_transcript_history()
        await self.restore_subagents()

    def _collect_run_events(self, payload: Mapping[str, Any]) -> None:
        """Tag mid-run journal events as collected after the final output."""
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
        """Per-model cost saved for ``session_id``, or for the live session when it is empty."""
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
        if payload.get("parent_id"):
            self._on_child_event(message.event_type, payload)
            if message.event_type == "question_asked":
                self._show_child_question(payload)
            return
        if message.event_type == "question_asked":
            self._show_question(payload)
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
        """Live background jobs and subagents across the agent's sessions; 0 before an agent exists."""
        if self._agent is None:
            return 0
        return running_background_tasks(self._agent.harness.child_tasks)

    def _refresh_background_tasks(self) -> None:
        self.query_one("#topbar", TopBar).set_background_tasks(self.background_task_count())

    on_control_plane_event = on_harness_event

    @work(exclusive=True, group="run_agent")
    async def run_agent(self, user_input: Content) -> None:
        from core_harness import HarnessCancelled, HarnessLimitExceeded

        generation = self._run_generation
        try:
            await self._run_agent_turn(user_input)
        except (HarnessCancelled, HarnessLimitExceeded, asyncio.CancelledError):
            if self._presenter is not None:
                self._presenter.flush_stream_to_log()
        except Exception as exc:  # noqa: BLE001
            if self._presenter is not None:
                self._presenter.flush_stream_to_log()
            # run_failed already raised the composer banner. Anything else
            # that escaped the harness, including SSL, uses that same banner.
            if self._ui_state.detail != "failed" and self._presenter is not None:
                self._presenter._show_banner("run_failed", {"message": str(exc)})
        finally:
            if generation != self._run_generation:
                # A newer turn already started; do not clobber its busy state
                # or dispatch the queue a second time.
                return
            child_question_pending = bool(
                self._pending_question_id and self._pending_question_agent_id
            )
            cancel_reason = self.sink.cancel_reason if self.sink.cancelled else None
            dispatch_queued = (
                not child_question_pending
                and bool(self._queued_turns)
                and cancel_reason not in {"user_cancel", "quit"}
            )
            if dispatch_queued:
                # Skip the idle chrome/focus pass — it forced a full layout
                # immediately before the next turn mounted more widgets.
                self.call_after_refresh(self._start_turn, self.pop_queued_turn())
                return
            if self._presenter is not None:
                self._ui_state.phase = "paused" if child_question_pending else "idle"
                self._presenter.refresh_chrome()
            self._busy = False
            if self._reload_queued:
                from coding_agent.tui.commands.manager import reload_project

                self._reload_queued = False
                self.run_worker(reload_project(self), exclusive=False)
            if not child_question_pending:
                self._pending_question_id = None
                self._pending_question_default = ""
            self.sink.reset_cancel()
            prompt = self.query_one("#prompt", PromptInput)
            if not child_question_pending:
                prompt.submit_on_enter = True
            prompt.disabled = False
            self._update_composer_hint()
            prompt.focus()

    async def _run_agent_turn(self, user_input: Content) -> HarnessResult:
        assert self._agent is not None
        result = await self._agent.run(user_input)
        return result


@dataclass
class SubagentRecord:
    """Live child-agent transcript, keyed by ``agent_id``."""

    agent_id: str
    parent_id: str
    label: str
    prompt: str
    status: str = "running"
    model_id: str = ""
    output_text: str = ""
    events: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    tools: list[dict[str, Any]] = field(default_factory=list)
    session_id: str = ""
    tool_call_id: str = ""
    run_id: str = ""
    config: dict[str, Any] = field(default_factory=dict)
    _seen_events: set[tuple[str, int]] = field(default_factory=set, repr=False)
    _widgets: list[Any] = field(default_factory=list, repr=False)

    def _tool(self, payload: dict[str, Any]) -> dict[str, Any]:
        call_id = str(payload.get("tool_call_id") or f"tool-{len(self.tools)}")
        existing = next(
            (tool for tool in self.tools if tool.get("id") == call_id),
            None,
        )
        if existing is not None:
            return existing
        tool = {
            "id": call_id,
            "name": str(payload.get("tool_name") or "tool"),
            "status": "preparing",
            "arguments": {},
            "raw_arguments": "",
            "summary": "",
            "result": "",
        }
        self.tools.append(tool)
        return tool

    def ingest(self, event_type: str, payload: dict[str, Any]) -> None:
        if event_type == "collected" or is_collected(payload):
            return
        if payload.get("parent_id") and (
            payload.get("agent_id") != self.agent_id
            or payload.get("parent_id") != self.parent_id
        ):
            return
        if payload.get("run_id") and isinstance(payload.get("seq"), int):
            key = (str(payload["run_id"]), payload["seq"])
            if key in self._seen_events:
                return
            self._seen_events.add(key)
        self.events.append((event_type, dict(payload)))
        if event_type == "run_started":
            self.run_id = str(payload.get("run_id") or self.run_id)
            self.session_id = str(payload.get("session_id") or self.session_id)
            self.status = "running"
            self.output_text = ""
            self.model_id = str(payload.get("model_id") or self.model_id)
        elif event_type == "tool_call_started":
            tool = self._tool(payload)
            tool["name"] = str(payload.get("tool_name") or tool["name"])
        elif event_type in {"tool_call_delta", "tool_call_arguments"}:
            tool = self._tool(payload)
            if event_type == "tool_call_arguments":
                raw = payload.get("arguments")
                if not isinstance(raw, str):
                    return
            else:
                raw = str(tool.get("raw_arguments") or "") + str(payload.get("delta") or "")
            tool["raw_arguments"] = raw
            tool["summary"] = raw
            try:
                arguments = json.loads(raw)
            except json.JSONDecodeError:
                arguments = None
            if isinstance(arguments, dict):
                tool["arguments"] = arguments
                tool["summary"] = compact_json(arguments)
        elif event_type == "tool_execution_started":
            tool = self._tool(payload)
            arguments = payload.get("arguments") or {}
            tool.update(
                name=str(payload.get("tool_name") or tool["name"]),
                status="running",
                arguments=arguments,
                summary=compact_json(arguments) if arguments else tool["summary"],
            )
        elif event_type == "tool_execution_completed":
            tool = self._tool(payload)
            result = payload.get("result") or ""
            tool.update(
                name=str(payload.get("tool_name") or tool["name"]),
                status=(
                    "failed" if str(payload.get("status") or "") == "error" else "done"
                ),
                result=preview_text(result, limit=400),
            )
        elif event_type == "text_delta":
            self.output_text += str(payload.get("delta") or "")
        elif event_type in {"run_completed", "agent_completed"}:
            self.status = "completed"
            if payload.get("output_text"):
                self.output_text = str(payload["output_text"])
        elif event_type in {"run_failed", "run_cancelled", "run_limit_exceeded", "agent_failed"}:
            self.status = "cancelled" if event_type == "run_cancelled" or payload.get("error_type") == "HarnessCancelled" else "failed"
            if payload.get("message"):
                self.output_text = str(payload["message"])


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
    BINDINGS = [
        Binding("escape,q", "close_modal", "Back to parent", show=False, priority=True),
        Binding("ctrl+x", "stop_child", "Stop child", show=False, priority=True),
    ]

    def __init__(self, record: SubagentRecord | None = None, workspace: Any = None,
                 *, background_tasks: Callable[[], int], subagents: Mapping[str, SubagentRecord],
                 child_id: str = "", parent_id: str = "") -> None:
        from coding_agent.tui.events import EventPresenter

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
        self._ui_state = UiRunState()
        self._presenter = EventPresenter(
            state=self._ui_state, view=self, set_status=self._set_status,
            workspace=str(self.workspace), schedule_flush=self._schedule_stream_flush,
            compaction_update=lambda text: self.add_notice(text, "success"),
        )

    def compose(self):  # type: ignore[no-untyped-def]
        yield TopBar(id="topbar", background_tasks=self._background_tasks)
        yield Static(id="child-heading", markup=False)
        yield TranscriptScroll(id="transcript")
        yield Input(placeholder="Message or continue this child", id="child-message")
        yield Static("Enter sends · Esc back · Ctrl+X stop child", id="child-back")
        yield Static(id="status")

    def on_mount(self) -> None:
        if self.record is None:
            self.record = self._app_subagents.get(self.child_id)
        if self.record is None or self.record.parent_id != self.parent_id:
            self.add_notice("Child session not found for this parent.", "error")
            return
        self._mount_transcript(UserMessage(self.record.prompt or "Child task"))
        self._ready = True
        self.refresh_record()
        self.set_interval(1, self.refresh_record)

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

    async def on_input_submitted(self, event: Input.Submitted) -> None:
        event.stop()
        message = event.value.strip()
        if not message:
            return
        agent = self.app._agent
        tool = agent.harness.tools.get("message_agent") if agent else None
        if tool is None:
            self.add_notice("Child messaging unavailable.", "error")
            return
        result = await tool.execute(sink=agent.sink, args={"child_id": self.child_id, "message": message})
        self.add_notice(str(result))
        if not str(result).startswith("error:"):
            self._mount_transcript(UserMessage(message))
            event.input.value = ""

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


class SubagentWidget(ToolCallWidget):
    """Clickable parent-transcript row for a child agent."""

    keep_in_transcript = True

    def __init__(self, call_id: str, tool_name: str) -> None:
        self.record: Optional[SubagentRecord] = None
        super().__init__(call_id, tool_name)
        self.add_class("subagent-call")

    def _tool_title(self) -> tuple[str, str]:
        return ("Subagent", "↳")

    def _summary(self) -> str:
        return (
            self.record.label
            if self.record
            else str(
                self.arguments.get("label")
                or self.arguments.get("prompt")
                or self.raw_arguments
            )
        )

    def _body_rows(self) -> list[Any]:
        prompt = (
            self.record.prompt
            if self.record
            else str(self.arguments.get("prompt") or "")
        )
        rows: list[Any] = []
        if prompt:
            rows.append(Text(clip_text(prompt, 240), style="#8aa8a5"))
        rows.append(Text("↳  click to open child transcript", style="underline #7186c7"))
        return rows

    def bind(self, record: SubagentRecord) -> None:
        self.record = record
        if self not in record._widgets:
            record._widgets.append(self)
        self.refresh_content()

    def refresh_content(self) -> None:
        if self.record is not None:
            self.status = {"completed": "done", "running": "running"}.get(self.record.status, "failed")
        super().refresh_content()

    def on_bash_tool_header_toggle(self, event: BashToolHeader.Toggle) -> None:
        event.stop()
        self.open_screen()

    def open_detail(self) -> None:
        """Subagent cards open their transcript instead of a tool-detail modal."""

    def open_screen(self) -> bool:
        if self.record is None:
            self.app.notify("Child is starting; its session will be available shortly.")
            return False
        self.app.open_subagent(self.record)
        return True


class SubagentSurface:
    """Child-agent event wiring mixed into CodingAgentApp."""

    def _bind_spawn_widget(self, record: SubagentRecord) -> None:
        if record.tool_call_id:
            match = self._tools.get(record.tool_call_id)
            if isinstance(match, SubagentWidget):
                match.bind(record)
            return
        candidates = [
            item
            for item in self._tools.values()
            if isinstance(item, SubagentWidget) and item.record is None
        ]
        if not candidates:
            return
        match = next(
            (
                item
                for item in candidates
                if (
                    not record.prompt
                    or item.arguments.get("prompt") == record.prompt
                )
                and (
                    not record.label
                    or item.arguments.get("label") in {record.label, None, ""}
                )
            ),
            None,
        )
        if match is not None:
            match.bind(record)

    def _on_agent_spawned(self, payload: dict[str, Any]) -> None:
        child_id = str(payload.get("child_id") or "")
        if not child_id:
            return
        record = self._subagents.get(child_id) or SubagentRecord(
            agent_id=child_id,
            parent_id=str(payload.get("agent_id") or ""),
            label=str(payload.get("label") or "subagent"),
            prompt=str(payload.get("prompt") or ""),
            model_id=str(payload.get("model_id") or ""),
        )
        record.tool_call_id = str(
            payload.get("parent_call_id") or payload.get("tool_call_id") or record.tool_call_id
        )
        record.session_id = str(payload.get("child_session_id") or child_id)
        record.label = str(payload.get("label") or record.label)
        record.prompt = str(payload.get("prompt") or record.prompt)
        record.config = {key: payload.get(key) for key in ("model_id", "max_turns", "reasoning_effort")}
        if child_id:
            self._subagents[child_id] = record
        self._bind_spawn_widget(record)
        self._refresh_subagent_screen(record)
        self._refresh_subagent_tasks()
        self._refresh_background_tasks()

    def _on_agent_finished(self, event_type: str, payload: dict[str, Any]) -> None:
        child_id = str(payload.get("child_id") or "")
        record = self._subagents.get(child_id)
        if record is None:
            return
        if payload.get("agent_id") and payload["agent_id"] != record.parent_id:
            return
        before = len(record.events)
        record.ingest(event_type, payload)
        if len(record.events) == before:
            return
        if self._pending_question_agent_id == child_id:
            from coding_agent.tui.composer.input import PromptInput
            from coding_agent.tui.composer.slash_menu import SlashMenu
            self._pending_question_id = None
            self._pending_question_agent_id = ""
            self._pending_question_default = ""
            self.query_one("#slash-menu", SlashMenu).set_commands(())
            self.query_one("#approval-menu", SlashMenu).set_commands(())
            prompt = self.query_one("#prompt", PromptInput)
            prompt.submit_on_enter = False
            prompt.disabled = self._busy
            self._update_composer_hint()
        self._refresh_subagent_widgets(record)
        self._refresh_subagent_screen(record)
        self._refresh_subagent_tasks()
        self._refresh_background_tasks()
        self.add_notice(f"Subagent {record.label} {record.status} · Ctrl+G to inspect")

    def _on_child_event(self, event_type: str, payload: dict[str, Any]) -> None:
        agent_id = str(payload.get("agent_id") or "")
        if not agent_id or not payload.get("parent_id"):
            return
        record = self._subagents.get(agent_id)
        if record is None:
            record = SubagentRecord(
                agent_id=agent_id,
                parent_id=str(payload.get("parent_id") or ""),
                label="subagent",
                prompt="",
                model_id=str(payload.get("model_id") or ""),
            )
            record.tool_call_id = str(payload.get("parent_call_id") or "")
            if agent_id:
                self._subagents[agent_id] = record
            self._bind_spawn_widget(record)
        record.ingest(event_type, payload)
        self._refresh_subagent_widgets(record)
        self._refresh_subagent_screen(record)

    def _show_child_question(self, payload: Mapping[str, Any]) -> None:
        """Surface child questions through the parent's interactive composer."""
        if isinstance(self.screen, SubagentScreen):
            from coding_agent.tui.screens.modal import dismiss_overlay

            dismiss_overlay(self.screen)
            self.call_after_refresh(self._show_question, dict(payload))
            return
        self._show_question(payload)

    def _refresh_subagent_widgets(self, record: SubagentRecord) -> None:
        """Repaint parent cards only when their visible status changes.

        Child text and tool events can arrive continuously from many agents.
        Their parent cards show status, not the child transcript, so refreshing
        them on every event creates avoidable layout work.
        """
        for widget in record._widgets:
            if isinstance(widget, SubagentWidget) and widget.record is record:
                status = {"completed": "done", "running": "running"}.get(record.status, "failed")
                if widget.status != status:
                    widget.refresh_content()

    def _refresh_subagent_screen(self, record: SubagentRecord) -> None:
        screen = self.screen
        if isinstance(screen, SubagentScreen) and screen.child_id == record.agent_id:
            screen.refresh_record()

    def open_subagent(self, record: SubagentRecord) -> None:
        self._subagents[record.agent_id] = record
        self.push_screen(SubagentScreen(
            child_id=record.agent_id, parent_id=record.parent_id, workspace=self.workspace,
            background_tasks=self.background_task_count, subagents=self._subagents,
        ))

    def action_subagents(self) -> None:
        self.push_screen(SubagentTasksScreen(self._subagents))

    def _refresh_subagent_tasks(self) -> None:
        if isinstance(self.screen, SubagentTasksScreen):
            self.screen.refresh_tasks()

    async def cancel_subagent(self, child_id: str) -> None:
        if self._agent is None:
            return
        record = self._agent.harness.child_tasks.get(child_id)
        if record is not None and record.task is not None and not record.task.done():
            import asyncio
            record.task.cancel()
            await asyncio.gather(record.task, return_exceptions=True)

    async def restore_subagents(self) -> None:
        if self._agent is None:
            return
        store = self._agent.session_store
        if store is None:
            return
        for metadata in await store.load_children(parent_session_id=self._agent.session_id):
            child_id = metadata["child_id"]
            if child_id in self._subagents:
                continue
            self._on_agent_spawned(metadata)
            record = self._subagents[child_id]
            for event_type, payload in await store.load_events(session_id=record.session_id):
                record.ingest(event_type, payload)
            record.status = metadata["status"]
            record.output_text = metadata["output_text"] or record.output_text
            if record.status == "running":
                record.status = "interrupted"
            self._refresh_subagent_widgets(record)


class SubagentTasksScreen(ModalBase[None]):
    """Stable access to child sessions even after parent transcript compaction."""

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
            from coding_agent.tui.screens.modal import dismiss_overlay

            dismiss_overlay(self)
            self.app.call_after_refresh(self.app.open_subagent, record)
