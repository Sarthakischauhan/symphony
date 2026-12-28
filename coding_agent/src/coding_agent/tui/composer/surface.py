from __future__ import annotations

from typing import TYPE_CHECKING, Any, Mapping, Optional

from textual import events
from textual.widget import Widget
from textual.widgets import Button, OptionList, TextArea
from textual.worker import WorkerState, get_current_worker

from coding_agent.commands.catalog import (
    command_matches,
    effort_matches,
    effort_options_for_model,
    model_matches,
    model_supports_effort,
    personality_matches,
)
from coding_agent.config.credentials import OFFLINE_HINT
from coding_agent.extensions.roots import BUNDLED_SKILLS
from coding_agent.tui.chrome import DEFAULT_HINT, ComposerOverlay
from coding_agent.tui.composer.input import PromptInput, QueuedPrompt, QueuedTurn
from coding_agent.tui.composer.menu import SlashMenu
from coding_agent.tui.images import build_user_content
from coding_agent.tui.screens.files import active_file_mention, complete_file_mention
from coding_agent.tui.screens.threads import (
    active_thread_mention,
    complete_thread_mention,
    load_thread_options,
    thread_matches,
)
from coding_agent.tui.transcript import Notice, UserMessage

if TYPE_CHECKING:
    from coding_agent.addons.persistence.jsonl import JsonlPersistence


def _user_row(turn: QueuedTurn) -> UserMessage:
    return UserMessage(turn.text, pasted_chunks=turn.pasted_chunks, images=turn.images)


class ComposerSurface:
    @property
    def question_pending(self) -> bool:
        return self._pending_question_id is not None

    def slash_menu(self) -> SlashMenu:
        return self.query_one("#slash-menu", SlashMenu)

    def approval_menu(self) -> SlashMenu:
        return self.query_one("#approval-menu", SlashMenu)

    async def _submit_startup_draft(self) -> None:
        pending, self._startup_submission = self._startup_submission, None
        if pending is None or self._agent is None or self._pending_question_id is not None:
            return
        event, text, images = pending
        prompt = event.input
        if self.focused is prompt and prompt.expanded_value(prompt.text) == text and prompt.images == images:
            await self.on_prompt_input_submitted(event)

    async def on_prompt_input_submitted(self, event: PromptInput.Submitted) -> None:
        self._startup_submission = None
        draft = event.input.expanded_value(event.input.text)
        if self._startup is not None:
            if draft.strip():
                self._startup_submission = (event, draft, event.input.images)
            return
        text = draft.strip()
        pasted_chunks = event.input.take_pasted_chunks()
        event.input.load_text("")
        if self._pending_question_id is not None:
            images = event.input.take_images()
            approval_menu = self.approval_menu()
            if approval_menu.display and approval_menu.selected_value:
                await self.answer_question(approval_menu.selected_value)
                if text:
                    turn = QueuedTurn(build_user_content(text, images), text, pasted_chunks, images)
                    await self._submit_turn(turn, steer=event.steer)
                return
            await self.answer_question(self._submitted_question_answer(text))
            return
        if not text:
            event.input.take_images()
            await self.send_next_queued()
            return
        self.slash_menu().set_commands(())
        images = event.input.take_images()
        if text.startswith("/"):
            if self._agent is not None:
                from coding_agent.addons.skills.invoke import prepare_turn

                invoked = prepare_turn(self._agent, text)
                if invoked != text:
                    turn = QueuedTurn(build_user_content(invoked, images), text, pasted_chunks, images)
                    await self._submit_turn(turn, steer=event.steer)
                    return
            await self._run_slash_command(text)
            return
        if self._agent is None:
            self.add_notice(OFFLINE_HINT, "error")
            return
        await self._submit_turn(
            QueuedTurn(build_user_content(text, images), text, pasted_chunks, images), steer=event.steer
        )

    async def _submit_turn(self, turn: QueuedTurn, *, steer: bool) -> None:
        if not self._busy:
            self._start_turn(turn)
            return
        assert self._agent is not None
        await self._agent.harness.send(
            turn.content, delivery="steer" if steer else "queue", wake=not self._forking,
            payload=turn.inbox_payload(),
        )
        await self.refresh_inputs()

    async def refresh_inputs(self) -> None:
        if self._agent is None:
            return
        self._inputs_read += 1
        read = self._inputs_read
        items = await self._agent.harness.inbox.user_items()
        if read == self._inputs_read and self.is_running:
            self._pending_inputs = items
            self.query_one("#queued-prompt-row", QueuedPrompt).refresh_queue(items, busy=self._busy)

    def schedule_inputs_refresh(self) -> None:
        self.run_worker(self.refresh_inputs(), exclusive=False, group="inputs")

    async def send_next_queued(self) -> None:
        if self._agent is None or not self._pending_inputs:
            return
        inbox = self._agent.harness.inbox
        if not self._busy:
            await inbox.resume()
            return
        queued = next((item for item in self._pending_inputs if item.delivery == "queue"), None)
        if queued is not None:
            await inbox.redirect(queued.id, "steer")
            await self.refresh_inputs()

    def edit_last_queued(self) -> bool:
        if not self._pending_inputs:
            return False
        if not self._editing_input:
            self._editing_input = True
            self.query_one("#prompt", PromptInput).disabled = True
            newest = max(self._pending_inputs, key=lambda item: (item.created_at, item.sequence))
            self.run_worker(self._edit_input(newest.id), exclusive=False, group="edit-input")
        return True

    async def _edit_input(self, item_id: str) -> None:
        assert self._agent is not None
        harness = self._agent.harness
        prompt = self.query_one("#prompt", PromptInput)
        try:
            item = await harness.inbox.withdraw(item_id)
            if item is None:
                self.add_notice("The agent already has that message.")
            elif prompt.text or self._pending_question_id is not None:
                await harness.send(item.content, delivery=item.delivery, payload=item.payload)
            else:
                prompt.restore_turn(QueuedTurn.from_inbox(item.content, item.payload))
                prompt.submit_on_enter = True
            await self.refresh_inputs()
        finally:
            self._editing_input = False
            prompt.disabled = False
            prompt.focus()

    def show_delivered_input(self, payload: Mapping[str, Any]) -> None:
        self._mount_process_item(_user_row(QueuedTurn.from_inbox(payload["content"], payload["payload"])))
        self.schedule_inputs_refresh()

    def show_opening(self, payload: Mapping[str, Any]) -> None:
        opened = payload.get("input")
        self._mount_transcript(
            Notice("Background work finished · continuing") if opened is None
            else _user_row(QueuedTurn.from_inbox(opened["content"], opened["payload"]))
        )
        self.set_thinking("Thinking…")
        self.schedule_inputs_refresh()

    def _start_turn(self, turn: QueuedTurn) -> None:
        self._begin_turn(_user_row(turn))
        self.call_after_refresh(self.run_agent, turn.content)

    def _begin_turn(self, row: Optional[Widget]) -> None:
        from coding_agent.agent import CodingAgent

        if isinstance(self._agent, CodingAgent):
            self._agent.turn_recap.cancel()
        self._run_generation += 1
        self._escape_confirm_until = 0.0
        self.sink.reset_cancel()
        self._assistant = None
        self._thinking = None
        self._reasoning = None
        self._process = None
        self._tools = {}
        self._tool_groups = {}
        self._open_tool_group = None
        self._opening = row is None
        if row is not None:
            self._mount_transcript(row)
            self.set_thinking("Thinking…")
        self._busy = True
        self._set_status("")

    async def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "queued-send-now":
            await self.send_next_queued()
            self.query_one("#prompt", PromptInput).focus()
        elif event.button.id == "queued-edit":
            if self.query_one("#prompt", PromptInput).text:
                self.add_notice("Clear the composer before editing a queued message.")
                return
            self.edit_last_queued()

    def _composer_menu(self) -> SlashMenu:
        approval_menu = self.approval_menu()
        return approval_menu if approval_menu.display else self.slash_menu()

    def _show_file_matches(self, menu: SlashMenu, query: str) -> None:
        cached = self._file_index.cached_matches(query)
        if cached is not None:
            menu.set_files(cached)
        if self._file_index.fresh:
            return
        walking = any(
            worker.group == "file-index"
            and worker.state in {WorkerState.PENDING, WorkerState.RUNNING}
            for worker in self.workers
        )
        if not walking:
            self.run_worker(
                self._walk_workspace, thread=True, group="file-index", exit_on_error=False
            )

    def _walk_workspace(self) -> None:
        self._file_index.rebuild()
        if not get_current_worker().is_cancelled:
            self.call_from_thread(self._file_index_ready)

    def _file_index_ready(self) -> None:
        if self._pending_question_id is not None:
            return
        prompt = self.query_one("#prompt", PromptInput)
        mention = active_file_mention(prompt.text)
        if mention is not None:
            _start, query = mention
            self._show_file_matches(self._composer_menu(), query)

    def _show_thread_matches(self, menu: SlashMenu, query: str) -> None:
        if self._agent is None or self._agent.session_store is None:
            return
        if self._thread_options is not None:
            menu.set_threads(thread_matches(self._thread_options, query, current=self._agent.session_id))
        if self._thread_options is None or not query:
            self.run_worker(
                self._load_threads(self._agent.session_store),
                exclusive=True,
                group="thread-options",
                exit_on_error=False,
            )

    def show_active_thread_mention(self) -> None:
        mention = active_thread_mention(self.query_one("#prompt", PromptInput).text)
        if mention is not None:
            _start, query = mention
            self._show_thread_matches(self._composer_menu(), query)

    async def _load_threads(self, store: JsonlPersistence) -> None:
        self._thread_options = await load_thread_options(store)
        if self._pending_question_id is not None or self._agent is None:
            return
        mention = active_thread_mention(self.query_one("#prompt", PromptInput).text)
        if mention is not None:
            _start, query = mention
            self._composer_menu().set_threads(
                thread_matches(self._thread_options, query, current=self._agent.session_id)
            )

    def on_text_area_changed(self, event: TextArea.Changed) -> None:
        if not isinstance(event.text_area, PromptInput) or event.text_area.menus is not self:
            return
        if self._pending_question_id is not None:
            return
        text = event.text_area.text
        menu = self._composer_menu()
        if text and not text.startswith("/") and "@" not in text and "#" not in text and not menu.display:
            return
        thread_mention = active_thread_mention(text)
        mention = active_file_mention(event.text_area.text)
        if mention is not None:
            _start, query = mention
            self._show_file_matches(menu, query)
        elif thread_mention is not None:
            _start, query = thread_mention
            self._show_thread_matches(menu, query)
        elif event.text_area.text.startswith("/model "):
            current = self._agent.harness.model_id if self._agent is not None else ""
            menu.set_models(
                model_matches(
                    event.text_area.text.removeprefix("/model "),
                    self._model_options,
                ),
                current,
            )
        elif event.text_area.text.startswith("/personality "):
            current = self.config.personality or ""
            menu.set_personalities(
                personality_matches(event.text_area.text.removeprefix("/personality ")),
                current,
            )
        elif event.text_area.text.startswith("/effort "):
            current = "default"
            efforts = ()
            if self._agent is not None:
                current = self._agent.harness.reasoning_effort or "default"
                efforts = effort_options_for_model(self._agent.harness.model_id)
            menu.set_efforts(
                effort_matches(
                    event.text_area.text.removeprefix("/effort "),
                    efforts,
                ),
                current,
            )
        else:
            model_id = self._agent.harness.model_id if self._agent is not None else ""
            extra = ()
            if self._agent is not None:
                from coding_agent.addons.skills.invoke import skill_slash_commands

                extra = (*self._agent.user_addons.surface.slash_commands, *skill_slash_commands(self._agent))
            menu.set_commands(
                command_matches(
                    event.text_area.text,
                    include_effort=model_supports_effort(model_id),
                    extra=extra,
                )
            )

    def on_key(self, event: events.Key) -> None:
        prompt = self.focused
        if not isinstance(prompt, PromptInput) or prompt.menus is not self:
            return
        if event.key in {"ctrl+enter", "control+enter"}:
            prompt.action_steer()
            event.prevent_default()
            event.stop()
            return
        menu = self._composer_menu()
        if not menu.display:
            return

        if event.key in {"up", "down"}:
            menu.move_selection(-1 if event.key == "up" else 1)
            event.prevent_default()
            event.stop()
            return
        if event.key in {"tab", "enter"} and menu.selected_value:
            self.choose_menu_option(menu, submit=event.key == "enter")
            event.prevent_default()
            event.stop()
        elif event.key == "enter" and self._pending_question_id is not None:
            self.call_later(prompt.action_submit)
            event.prevent_default()
            event.stop()

    def on_option_list_option_selected(
        self, event: OptionList.OptionSelected
    ) -> None:
        if event.option_list.id not in {"slash-menu", "approval-menu"}:
            return
        menu = event.option_list
        assert isinstance(menu, SlashMenu)
        if menu.select_option_index(event.option_index):
            if self._pending_question_id is not None and menu._multi_select:
                choice = menu.selected_value
                if choice in menu._selected_questions:
                    menu._selected_questions.remove(choice)
                else:
                    menu._selected_questions.add(choice)
                menu._render_options()
                self.query_one("#prompt", PromptInput).focus()
            else:
                self.choose_menu_option(menu, submit=True)
        event.stop()

    def _submitted_question_answer(self, text: str) -> str:
        approval_menu = self.approval_menu()
        if approval_menu.display and approval_menu.selected_value:
            return approval_menu.selected_value
        return text or self._pending_question_default

    def choose_menu_option(self, menu: SlashMenu, *, submit: bool) -> None:
        prompt = self.query_one("#prompt", PromptInput)
        if self._pending_question_id is not None and submit:
            answer = menu.selected_value
            menu.set_commands(())
            self.call_later(self.answer_question, answer)
            prompt.focus()
            return
        if menu.is_file_selector:
            prompt.value, cursor = complete_file_mention(
                prompt.value,
                menu.selected_value.removeprefix("@"),
            )
            prompt.cursor_position = cursor
            menu.set_commands(())
        elif menu.is_thread_selector:
            prompt.value, cursor = complete_thread_mention(
                prompt.value,
                menu.selected_value.removeprefix("#"),
            )
            prompt.cursor_position = cursor
            menu.set_commands(())
        else:
            prompt.value = menu.selected_value
            prompt.cursor_position = len(prompt.value)
            if submit:
                menu.set_commands(())
                self.call_later(prompt.action_submit)
        prompt.focus()

    async def _run_slash_command(self, value: str) -> None:
        command, _, argument = value[1:].partition(" ")
        if command.lower() == "addon":
            if self._busy:
                self.add_notice("/addon is unavailable while a turn is running.", "warning")
                return
            if self._agent is None:
                self.add_notice(OFFLINE_HINT, "error")
                return
            skill_path = BUNDLED_SKILLS / "addon-authoring" / "SKILL.md"
            prompt = (
                "Read the Symphony addon-authoring skill at the path below with read_file and follow it, then create or improve a "
                "user addon for this request. Use the supported addon API and user addon "
                "directory documented here. Do not modify Symphony's built-in source unless "
                "I explicitly ask.\n\n"
                f"{skill_path}"
            )
            if argument.strip():
                prompt += f"\n\nAddon request: {argument.strip()}"
            self._start_turn(QueuedTurn(prompt, prompt, (), ()))
            return
        await self._command_manager.run(value)

    def add_update(self, text: str, hint: str = "", *, sticky: bool = False) -> None:
        overlay = self.screen_stack[0].query_one("#composer-overlay", ComposerOverlay)
        overlay.show(text, hint or DEFAULT_HINT, sticky=sticky)

    def _update_composer_hint(self) -> None:
        self._set_status("")
