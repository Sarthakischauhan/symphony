from __future__ import annotations

import json
from typing import Any, Mapping

from coding_agent.tui.composer.form import QuestionForm
from coding_agent.tui.composer.input import PromptInput, QueuedTurn
from coding_agent.tui.composer.menu import SlashMenu

REVIEW_HINT = " Enter submit  ·  Tab/←→ switch  ·  Esc cancel"
REVIEW_MISSING_HINT = " Enter next unanswered  ·  Tab/←→ switch  ·  Esc cancel"


class QuestionSurface:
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
        self._question_form = None
        self._ui_state.phase = "paused"
        self._ui_state.detail = "waiting for user"
        self._update_composer_hint()
        prompt = self.query_one("#prompt", PromptInput)
        steps = payload.get("questions")
        if kind != "approval" and isinstance(steps, list) and len(steps) > 1:
            self._question_form = QuestionForm(steps)
            self._render_question_form()
            return
        menu = self.query_one(
            "#approval-menu" if kind == "approval" else "#slash-menu",
            SlashMenu,
        )
        options = payload.get("question_options") or []
        descriptions = {str(option.get("label", "")): "\n".join(
            str(value) for value in (option.get("description"), option.get("preview")) if value
        ) for option in options if isinstance(option, dict)}
        recommended = frozenset(
            str(option.get("label", "")) for option in options
            if isinstance(option, dict) and option.get("recommended")
        )
        header = str(payload.get("question_header") or "")
        count = payload.get("question_count")
        index = payload.get("question_index")
        menu.set_question(
            question,
            choices,
            default=default,
            kind=kind,
            descriptions=descriptions,
            multi_select=bool(payload.get("multi_select")),
            tool_name=str(payload.get("tool_name") or ""),
            header=header,
            index=index if isinstance(index, int) else None,
            count=count if isinstance(count, int) else None,
            recommended=recommended,
        )
        prompt.submit_on_enter = kind == "approval"
        prompt.disabled = False
        prompt.read_only = False
        if not prompt.value.strip():
            prompt.value = "" if choices else default
            prompt.cursor_position = len(prompt.value)
        prompt.focus()

    def _render_question_form(self) -> None:
        form = self._question_form
        if form is None:
            return
        menu = self.query_one("#slash-menu", SlashMenu)
        prompt = self.query_one("#prompt", PromptInput)
        if form.reviewing:
            menu.set_question(
                "Review your answers",
                [],
                kind="question",
                header="Submit",
                tabs=form.tabs(),
                details=form.review_rows(),
                hint=REVIEW_HINT if form.complete else REVIEW_MISSING_HINT,
            )
            prompt.value = ""
            prompt.cursor_position = 0
            prompt.read_only = True
        else:
            step = form.current
            state = form.current_state
            assert step is not None and state is not None
            choice = min(max(state.choice, 0), max(len(step.labels) - 1, 0))
            menu.set_question(
                step.question,
                list(step.labels),
                default=step.labels[choice] if step.options else "",
                kind="question",
                descriptions=step.descriptions,
                multi_select=step.multi_select,
                header=step.header,
                index=form.index + 1,
                count=form.count,
                recommended=step.recommended,
                checked=state.checked if step.multi_select else (),
                tabs=form.tabs(),
                hint=form.question_hint(),
            )
            prompt.value = state.draft
            prompt.cursor_position = len(state.draft)
            prompt.read_only = False
        prompt.submit_on_enter = False
        prompt.disabled = False
        prompt.focus()
        self._update_composer_hint()

    @property
    def question_form_active(self) -> bool:
        return self._question_form is not None

    def _save_question_form_step(self) -> None:
        form = self._question_form
        if form is None or form.reviewing:
            return
        step = form.current
        state = form.current_state
        if step is None or state is None:
            return
        menu = self.query_one("#slash-menu", SlashMenu)
        prompt = self.query_one("#prompt", PromptInput)
        if step.options:
            state.choice = max(0, min(menu.selected_index, len(step.options) - 1))
        if step.multi_select:
            state.checked = set(menu._selected_questions)
        state.draft = prompt.value

    def navigate_question(self, offset: int) -> None:
        form = self._question_form
        if form is None:
            return
        self._save_question_form_step()
        form.move(offset)
        self._render_question_form()

    def confirm_question(self, text: str | None = None) -> None:
        form = self._question_form
        if form is None:
            return
        if form.reviewing:
            if not form.complete:
                form.index = form.first_unanswered()
                self._render_question_form()
                return
            self._submit_question_form()
            return
        step = form.current
        state = form.current_state
        assert step is not None and state is not None
        self._save_question_form_step()
        if text is not None:
            state.draft = text
        typed = state.draft.strip()
        answer: str | list[str]
        if typed:
            answer = typed
        elif step.multi_select:
            answer = [option.label for option in step.options if option.label in state.checked]
        elif step.options:
            answer = step.options[state.choice].label
        else:
            answer = ""
        form.answers[step.id] = answer
        if form.index == form.count - 1:
            form.index = form.submit_index if form.complete else form.first_unanswered()
        else:
            form.index += 1
        self._render_question_form()

    def _submit_question_form(self) -> None:
        form = self._question_form
        if form is None:
            return
        answers = {
            step.id: form.answers.get(step.id, [] if step.multi_select else "")
            for step in form.steps
        }
        self._question_form = None
        self.query_one("#slash-menu", SlashMenu).set_commands(())
        self.call_later(self.answer_question, json.dumps({"answers": answers}, ensure_ascii=False))

    def _show_continuation(self, payload: Mapping[str, Any]) -> None:
        message = " ".join(str(payload.get("message") or "").split())
        if not message:
            message = "The response stream ended early. The response above may be incomplete."
        self._continuation_pending = True
        self._show_question({
            "request_id": f"continue-{payload.get('run_id') or payload.get('seq') or 'response'}",
            "question": "continue ?",
            "choices": ["continue"],
            "default": "continue",
            "kind": "question",
        })

    async def answer_question(self, answer: str) -> None:
        request_id = self._pending_question_id
        if request_id is None:
            return
        continuing = self._continuation_pending and request_id.startswith("continue-")
        self._pending_question_id = None
        self._pending_question_agent_id = ""
        self._pending_question_default = ""
        self._question_form = None
        self._continuation_pending = False
        self.query_one("#slash-menu", SlashMenu).set_commands(())
        self.query_one("#approval-menu", SlashMenu).set_commands(())
        if continuing:
            text = (answer or "continue").strip() or "continue"
            self._start_turn(QueuedTurn(text, text, (), ()))
        else:
            from core_harness import Answer

            self.submit_op(Answer(request_id, answer or ""))
            if self._agent is not None:
                self._agent.harness.inbox.poke()
        self._ui_state.phase = "thinking" if self._busy else "idle"
        self._ui_state.detail = "resuming" if self._busy else "ready"
        prompt = self.query_one("#prompt", PromptInput)
        prompt.submit_on_enter = True
        prompt.read_only = False
        prompt.disabled = self._editing_input
        self._update_composer_hint()
