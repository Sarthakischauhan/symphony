"""Ask-user question and approval flow mixed into CodingAgentApp."""

from __future__ import annotations

from typing import Any, Mapping

from coding_agent.tui.composer.input import PromptInput, QueuedPrompt
from coding_agent.tui.composer.slash_menu import SlashMenu


class QuestionSurface:
    """Ask-user composer flow mixed into CodingAgentApp."""

    def _show_question(self, payload: Mapping[str, Any]) -> None:
        request_id = str(payload.get("request_id") or "")
        question = str(payload.get("question") or "")
        choices = [str(choice) for choice in payload.get("choices") or []]
        default = str(payload.get("default") or "")
        kind = str(payload.get("kind") or "")
        size = payload.get("bytes")
        if kind == "approval" and isinstance(size, int):
            question = f"{question} ({size:,} bytes)"
        if not request_id or not question:
            self.add_notice("The agent sent an invalid question request.", "error")
            return
        self._pending_question_id = request_id
        self._pending_question_agent_id = str(payload.get("agent_id") or "") if payload.get("parent_id") else ""
        self._pending_question_default = default
        self._ui_state.phase = "paused"
        self._ui_state.detail = "waiting for user"
        self._update_composer_hint()
        menu = self.query_one(
            "#approval-menu" if kind == "approval" else "#slash-menu",
            SlashMenu,
        )
        options = payload.get("question_options") or []
        descriptions = {str(option.get("label", "")): "\n".join(
            str(value) for value in (option.get("description"), option.get("preview")) if value
        ) for option in options if isinstance(option, dict)}
        header = str(payload.get("question_header") or "")
        count = payload.get("question_count")
        index = payload.get("question_index")
        progress = f"Question {index}/{count} · " if isinstance(count, int) and count > 1 else ""
        menu.set_question(
            f"{progress}{header + ' · ' if header else ''}{question}",
            choices,
            default=default,
            kind=kind,
            descriptions=descriptions,
            multi_select=bool(payload.get("multi_select")),
            tool_name=str(payload.get("tool_name") or ""),
        )
        prompt = self.query_one("#prompt", PromptInput)
        prompt.submit_on_enter = kind == "approval"
        prompt.disabled = False
        # Keep a follow-up the user is already typing; approval choices live
        # in the menu, not in the composer.
        if not prompt.value.strip():
            prompt.value = "" if choices else default
            prompt.cursor_position = len(prompt.value)
        prompt.focus()
        if self._queued_turns:
            self.query_one("#queued-prompt-row", QueuedPrompt).refresh_queue(self._queued_turns)

    async def answer_question(self, answer: str) -> None:
        """Send ``answer`` for the pending question and return the composer to normal input."""
        request_id = self._pending_question_id
        if request_id is None:
            return
        self._pending_question_id = None
        self._pending_question_agent_id = ""
        self._pending_question_default = ""
        self.query_one("#slash-menu", SlashMenu).set_commands(())
        self.query_one("#approval-menu", SlashMenu).set_commands(())
        from core_harness import Answer

        self.submit_op(Answer(request_id, answer or ""))
        self._ui_state.phase = "thinking" if self._busy else "idle"
        self._ui_state.detail = "resuming" if self._busy else "ready"
        prompt = self.query_one("#prompt", PromptInput)
        prompt.submit_on_enter = True
        prompt.disabled = False
        self._update_composer_hint()
