"""Nested transcript UI for spawned child agents."""

from __future__ import annotations

from typing import Any, Mapping, Optional

from rich.text import Text
from textual.widgets import OptionList
from textual.widgets.option_list import Option

from coding_agent.tui.runtime.subagent_record import SubagentRecord
from coding_agent.tui.runtime.subagent_screen import SubagentScreen
from coding_agent.tui.screens.modal import ModalBase
from coding_agent.tui.tools import BashToolHeader, ToolCallWidget
from coding_agent.tui.transcript import clip_text

__all__ = ["SubagentRecord", "SubagentScreen", "SubagentSurface", "SubagentTasksScreen", "SubagentWidget"]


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
            from coding_agent.tui.composer import PromptInput, SlashMenu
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
