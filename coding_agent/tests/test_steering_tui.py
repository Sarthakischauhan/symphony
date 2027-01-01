from __future__ import annotations

import asyncio
import base64
from pathlib import Path
from typing import Awaitable, Callable

import pytest
from coding_agent.config.config import CodingAgentConfig, LearningConfig
from coding_agent.tui.app import CodingAgentApp
from coding_agent.tui.commands import fork_session, reload_project, resume_session, start_new_session
from coding_agent.tui.composer import PromptInput, SlashMenu
from coding_agent.tui.images import ImageAttachment
from coding_agent.tui.transcript import Notice, UserMessage
from core_ai.content import text_from_content
from scripted_registry import ScriptedRegistry
from textual.pilot import Pilot
from textual.widgets import Static

from coding_agent import CodingAgent

PROMPT = "build it"


class GatedRegistry(ScriptedRegistry):
    def __init__(self) -> None:
        super().__init__({PROMPT: [[("bash", {"command": "echo ok"})]]})
        self.gate = asyncio.Event()

    async def stream(self, model_id, messages, tools=None, **kwargs):
        if not self.calls:
            self.calls.append(list(messages))
            await self.gate.wait()
            self.calls.pop()
        async for event in super().stream(model_id, messages, tools, **kwargs):
            yield event


async def _wait_for(pilot: Pilot, condition: Callable[[], bool]) -> None:
    for _ in range(250):
        if condition():
            return
        await pilot.pause(0.02)
    raise AssertionError("condition not reached")


async def _send(app: CodingAgentApp, pilot: Pilot, text: str, key: str = "enter") -> None:
    app.query_one("#prompt", PromptInput).load_text(text)
    before = len(app._pending_inputs)
    await pilot.press(key)
    if app._busy and text != PROMPT:
        await _wait_for(pilot, lambda: len(app._pending_inputs) > before)
    await pilot.pause()


def _row(app: CodingAgentApp) -> str:
    return str(app.query_one("#queued-prompt-text", Static).render())


def _queued(app: CodingAgentApp) -> list[str]:
    return [item.text for item in app._pending_inputs]


def _user_rows(app: CodingAgentApp) -> list[str]:
    return [row.message_text for row in app.query(UserMessage)]


def _user_texts(messages: list) -> list[str]:
    return [text_from_content(message.content) for message in messages if message.role == "user"]


Scenario = Callable[[CodingAgentApp, Pilot, GatedRegistry], Awaitable[None]]


@pytest.fixture
def running(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Callable[[Scenario], None]:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)

    def run(scenario: Scenario) -> None:
        async def main() -> None:
            app = CodingAgentApp(workspace=tmp_path)
            async with app.run_test(size=(120, 40)) as pilot:
                await pilot.pause()
                await app.workers.wait_for_complete()
                registry = GatedRegistry()
                app._agent = CodingAgent(
                    registry=registry, model_id="fake:test", workspace=tmp_path, sink=app.sink,
                    config=CodingAgentConfig(learning=LearningConfig(enabled=False), unattended=True),
                )
                app.session_id = app._agent.session_id
                app._agent.harness.inbox.serve(app)
                await _send(app, pilot, PROMPT)
                await _wait_for(pilot, lambda: len(registry.calls) == 1)
                await scenario(app, pilot, registry)
                await app._agent.harness.inbox.close()

        asyncio.run(main())

    return run


def test_ctrl_enter_steers_the_active_run(running) -> None:
    async def scenario(app, pilot, registry) -> None:
        await _send(app, pilot, "use bcrypt", "ctrl+enter")
        assert _row(app) == "Steering: use bcrypt"
        assert _user_rows(app) == [PROMPT]
        assert not app.query_one("#queued-send-now").display
        registry.gate.set()
        await _wait_for(pilot, lambda: not app._busy and not app._pending_inputs)
        assert [_user_texts(call) for call in registry.calls] == [[PROMPT], [PROMPT, "use bcrypt"]]
        assert _user_rows(app) == [PROMPT, "use bcrypt"]
        assert not app.query_one("#queued-prompt-row").display

    running(scenario)


@pytest.mark.parametrize("trigger", ["enter", "button"])
def test_queued_messages_run_in_order_and_the_oldest_can_steer(running, trigger: str) -> None:
    async def scenario(app, pilot, registry) -> None:
        await _send(app, pilot, "first")
        await _send(app, pilot, "second")
        assert _row(app) == "Queued (2): first\n  2. second"
        if trigger == "enter":
            await pilot.press("enter")
        else:
            await pilot.click("#queued-send-now")
        await _wait_for(pilot, lambda: _row(app) == "Steering: first\nQueued: second")
        registry.gate.set()
        await _wait_for(pilot, lambda: len(registry.calls) == 3 and not app._busy)
        assert [_user_texts(call)[1:] for call in registry.calls] == [[], ["first"], ["first", "second"]]
        assert _user_rows(app) == [PROMPT, "first", "second"]
        assert "Background work finished · continuing" not in [row.message_text for row in app.query(Notice)]

    running(scenario)


def test_cancel_keeps_undelivered_messages_until_enter_resumes(running) -> None:
    async def scenario(app, pilot, registry) -> None:
        await _send(app, pilot, "use bcrypt", "ctrl+enter")
        assert not app.query_one("#queued-send-now").display
        await _send(app, pilot, "later")
        await pilot.press("escape", "escape")
        await _wait_for(pilot, lambda: not app._busy)
        await pilot.pause(0.1)
        assert not app._busy and _row(app) == "Steering: use bcrypt\nQueued: later"
        assert app.query_one("#queued-send-now").display
        [waiting] = [row.message_text for row in app.query(Notice) if "waiting" in row.message_text]
        assert waiting == (
            "Your messages are waiting · automatic follow-up paused because the last run was "
            "cancelled; send a message to continue"
        )
        registry.gate.set()
        await pilot.press("enter")
        await _wait_for(pilot, lambda: not app._busy and not app._pending_inputs)
        assert _user_rows(app) == [PROMPT, "use bcrypt", "later"]

    running(scenario)


def test_steering_that_lands_after_the_last_turn_starts_the_next_run(running) -> None:
    async def scenario(app, pilot, registry) -> None:
        harness = app._agent.harness
        end_run = harness.inbox.end_run
        late = ["add tests"]

        async def steer_then_end(session_id: str, status: str) -> None:
            if late:
                await harness.send(late.pop())
            await end_run(session_id, status)

        harness.inbox.end_run = steer_then_end
        registry.gate.set()
        await _wait_for(pilot, lambda: len(registry.calls) == 3 and not app._busy)
        assert _user_texts(registry.calls[2]) == [PROMPT, "add tests"]
        assert _user_rows(app) == [PROMPT, "add tests"]

    running(scenario)


def test_up_edits_the_last_queued_message_with_its_attachments(running) -> None:
    async def scenario(app, pilot, registry) -> None:
        prompt = app.query_one("#prompt", PromptInput)
        await _send(app, pilot, "first")
        prompt._insert_paste("line one\nline two")
        prompt._images.append(ImageAttachment("[Image 2]", "a.png", "image/png", base64.b64encode(b"x").decode()))
        prompt.insert(" [Image 2]")
        await pilot.press("enter")
        await _wait_for(pilot, lambda: len(app._pending_inputs) == 2)
        sent = app._pending_inputs[-1]
        assert sent.payload["images"] == ["[Image 2]"] and sent.payload["pasted"] == [[0, 17]]

        await pilot.press("up")
        await _wait_for(pilot, lambda: prompt.text == "[17 chars] [Image 2]" and not app._editing_input)
        assert _queued(app) == ["first"]
        await pilot.press("up")
        await pilot.pause()
        assert _queued(app) == ["first"]
        await pilot.press("enter")
        await _wait_for(pilot, lambda: len(app._pending_inputs) == 2)
        again = app._pending_inputs[-1]
        assert (again.content, again.payload) == (sent.content, sent.payload)

        await pilot.press("up")
        await _wait_for(pilot, lambda: bool(prompt.text) and not app._editing_input)
        prompt.load_text("")
        await pilot.press("up")
        await _wait_for(pilot, lambda: prompt.text == "first" and not app._editing_input)
        assert not app._pending_inputs
        registry.gate.set()
        await _wait_for(pilot, lambda: not app._busy)

    running(scenario)


def test_queue_survives_a_restart_and_waits_for_the_user(running) -> None:
    async def scenario(app, pilot, registry) -> None:
        await _send(app, pilot, "later")
        await pilot.press("escape", "escape")
        await _wait_for(pilot, lambda: not app._busy)
        await app._agent.harness.inbox.close()
        previous = app._agent
        app._agent = CodingAgent(
            registry=registry, model_id="fake:test", workspace=app.workspace, sink=app.sink,
            session_id=previous.session_id, config=previous.config,
        )
        app._pending_inputs = []
        app._agent.harness.inbox.serve(app)
        await app.refresh_inputs()
        await pilot.pause(0.1)
        assert not app._busy and _row(app) == "Queued: later"
        registry.gate.set()
        await pilot.press("enter")
        await _wait_for(pilot, lambda: not app._busy and not app._pending_inputs)
        assert _user_texts(registry.calls[-1]) == [PROMPT, "later"]

    running(scenario)


def test_approval_keeps_the_draft_and_the_queue(running) -> None:
    async def scenario(app, pilot, registry) -> None:
        await _send(app, pilot, "queued follow-up")
        prompt = app.query_one("#prompt", PromptInput)
        prompt.load_text("then run the linter")
        app.sink.interaction.expect("approval-keep")
        app._show_question({
            "request_id": "approval-keep", "question": "Allow bash command once?\n`uv run pytest`",
            "choices": ["Allow once", "Deny"], "default": "Allow once", "kind": "approval", "tool_name": "bash",
        })
        await pilot.pause()
        assert app.query_one("#queued-prompt-row").display
        app.choose_menu_option(app.query_one("#approval-menu", SlashMenu), submit=True)
        await pilot.pause()
        assert prompt.value == "then run the linter" and not prompt.disabled
        assert _queued(app) == ["queued follow-up"]
        registry.gate.set()
        await _wait_for(pilot, lambda: not app._busy and not app._pending_inputs)

    running(scenario)


def test_long_queue_is_summarised(running) -> None:
    async def scenario(app, pilot, registry) -> None:
        for number in range(1, 7):
            await _send(app, pilot, f"task {number}")
        assert _row(app).splitlines() == [
            "Queued (6): task 1", "  2. task 2", "  3. task 3", "  4. task 4", "  +2 more",
        ]
        await pilot.press("escape", "escape")
        await _wait_for(pilot, lambda: not app._busy)

    running(scenario)


def test_crash_after_saving_an_opening_message_does_not_repeat_it(running) -> None:
    async def scenario(app, pilot, registry) -> None:
        await _send(app, pilot, "later")
        store = app._agent.inbox_store
        acknowledge = store.acknowledge

        async def crash(session_id: str, *, owner: str, ids: list[str]) -> None:
            raise OSError("process died")

        store.acknowledge = store.release = crash
        registry.gate.set()
        await _wait_for(pilot, lambda: len(registry.calls) == 3 and not app._busy)
        store.acknowledge = acknowledge
        await app._agent.harness.inbox.close()
        reopened = CodingAgent(
            registry=registry, model_id="fake:test", workspace=app.workspace, sink=app.sink,
            session_id=app._agent.session_id, config=app._agent.config,
        )
        await reopened.harness.run("after restart")
        assert _user_texts(registry.calls[-1]) == [PROMPT, "later", "after restart"]
        assert await reopened.harness.inbox.user_items() == []

    running(scenario)


def test_closing_the_inbox_during_a_run_it_opened_does_not_hang(running) -> None:
    async def scenario(app, pilot, registry) -> None:
        await _send(app, pilot, "later")
        await pilot.press("escape", "escape")
        await _wait_for(pilot, lambda: not app._busy)
        registry.calls.clear()
        await pilot.press("enter")
        await _wait_for(pilot, lambda: len(registry.calls) == 1)
        await asyncio.wait_for(app._agent.harness.inbox.close(), 3)
        registry.gate.set()
        await _wait_for(pilot, lambda: not app._busy)

    running(scenario)


def test_paused_steering_message_offers_send_now(running) -> None:
    async def scenario(app, pilot, registry) -> None:
        await _send(app, pilot, "use bcrypt", "ctrl+enter")
        await pilot.press("escape", "escape")
        await _wait_for(pilot, lambda: not app._busy and app.query_one("#queued-send-now").display)
        registry.gate.set()
        await pilot.click("#queued-send-now")
        await _wait_for(pilot, lambda: not app._busy and not app._pending_inputs)
        assert _user_rows(app) == [PROMPT, "use bcrypt"]

    running(scenario)


@pytest.mark.parametrize("switch", ["new", "resume"])
def test_switching_sessions_shows_that_sessions_queue(running, switch: str) -> None:
    async def scenario(app, pilot, registry) -> None:
        first = app.session_id
        await _send(app, pilot, "for the first session")
        await pilot.press("escape", "escape")
        await _wait_for(pilot, lambda: not app._busy)
        await start_new_session(app)
        await _wait_for(pilot, lambda: not app._pending_inputs)
        assert not app.query_one("#queued-prompt-row").display
        if switch == "resume":
            await resume_session(app, first)
            await _wait_for(pilot, lambda: _queued(app) == ["for the first session"])
            assert _row(app) == "Queued: for the first session"

    running(scenario)


def test_editing_keeps_the_remaining_image_after_another_was_removed(running) -> None:
    async def scenario(app, pilot, registry) -> None:
        prompt = app.query_one("#prompt", PromptInput)
        for number, data in ((1, b"one"), (2, b"two")):
            prompt._images.append(ImageAttachment(
                f"[Image {number}]", f"{number}.png", "image/png", base64.b64encode(data).decode()))
        prompt.load_text("compare [Image 2]")
        await pilot.press("enter")
        await _wait_for(pilot, lambda: len(app._pending_inputs) == 1)
        sent = app._pending_inputs[0]
        await pilot.press("up")
        await _wait_for(pilot, lambda: prompt.text == "compare [Image 2]" and not app._editing_input)
        assert [(image.marker, image.decoded()) for image in prompt.images] == [("[Image 2]", b"two")]
        await pilot.press("enter")
        await _wait_for(pilot, lambda: len(app._pending_inputs) == 1)
        assert app._pending_inputs[0].content == sent.content
        await pilot.press("escape", "escape")
        await _wait_for(pilot, lambda: not app._busy)

    running(scenario)


def test_a_slow_edit_loses_neither_the_message_nor_the_draft(running) -> None:
    async def scenario(app, pilot, registry) -> None:
        await _send(app, pilot, "first")
        await _send(app, pilot, "second")
        prompt = app.query_one("#prompt", PromptInput)
        inbox = app._agent.harness.inbox
        withdraw, release = inbox.withdraw, asyncio.Event()

        async def slow(item_id: str):
            item = await withdraw(item_id)
            await release.wait()
            return item

        inbox.withdraw = slow
        await pilot.press("up", "up", "x")
        assert prompt.text == ""
        release.set()
        await _wait_for(pilot, lambda: prompt.text == "second" and not app._editing_input)
        assert _queued(app) == ["first"] and prompt.has_focus and not prompt.disabled
        await pilot.press("escape", "escape")
        await _wait_for(pilot, lambda: not app._busy)

    running(scenario)


def test_an_edit_interrupted_by_a_question_goes_back_to_the_queue(running) -> None:
    async def scenario(app, pilot, registry) -> None:
        await _send(app, pilot, "queued")
        prompt = app.query_one("#prompt", PromptInput)
        inbox = app._agent.harness.inbox
        withdraw, release = inbox.withdraw, asyncio.Event()

        async def slow(item_id: str):
            item = await withdraw(item_id)
            await release.wait()
            return item

        inbox.withdraw = slow
        await pilot.press("up")
        app.sink.interaction.expect("q-1")
        app._show_question({"request_id": "q-1", "question": "Which one?", "choices": [], "default": "both"})
        release.set()
        await _wait_for(pilot, lambda: not app._editing_input)
        assert [item.text for item in await inbox.user_items()] == _queued(app) == ["queued"]
        assert prompt.text == "both" and not prompt.disabled
        await pilot.press("escape", "escape")
        await _wait_for(pilot, lambda: not app._busy)

    running(scenario)


def test_up_takes_back_the_message_sent_most_recently(running) -> None:
    async def scenario(app, pilot, registry) -> None:
        prompt = app.query_one("#prompt", PromptInput)
        await _send(app, pilot, "queued first")
        await _send(app, pilot, "steered second", "ctrl+enter")
        await pilot.press("up")
        await _wait_for(pilot, lambda: prompt.text == "steered second" and not app._editing_input)
        assert _queued(app) == ["queued first"]
        await pilot.press("escape", "escape")
        await _wait_for(pilot, lambda: not app._busy)

    running(scenario)


@pytest.mark.parametrize("ending", ["completes", "cancelled"])
def test_an_edit_still_open_when_the_run_ends_keeps_the_composer_locked(running, ending: str) -> None:
    async def scenario(app, pilot, registry) -> None:
        await _send(app, pilot, "almost right")
        prompt = app.query_one("#prompt", PromptInput)
        inbox = app._agent.harness.inbox
        withdraw, taken, release = inbox.withdraw, asyncio.Event(), asyncio.Event()

        async def slow(item_id: str):
            item = await withdraw(item_id)
            taken.set()
            await release.wait()
            return item

        inbox.withdraw = slow
        await pilot.press("up")
        await taken.wait()
        if ending == "completes":
            registry.gate.set()
        else:
            await pilot.press("escape", "escape")
        await _wait_for(pilot, lambda: not app._busy)
        await pilot.press("x")
        release.set()
        await _wait_for(pilot, lambda: not app._editing_input)
        await pilot.pause()
        assert prompt.text == "almost right" and prompt.has_focus and not prompt.disabled
        assert _user_rows(app) == [PROMPT] and _queued(app) == []

    running(scenario)


def test_a_message_sent_as_a_fork_begins_moves_to_the_fork(running) -> None:
    async def scenario(app, pilot, registry) -> None:
        registry.gate.set()
        await _wait_for(pilot, lambda: not app._busy)
        source, inbox, store = app.session_id, app._agent.harness.inbox, app._agent.persistence
        user_items, fork = inbox.user_items, store.fork_session
        sent: list[bool] = []

        async def type_once() -> None:
            if app._forking and not sent:
                sent.append(True)
                await inbox.harness.send("typed early", delivery="queue", wake=False)

        async def reading(session_id: str | None = None):
            await type_once()
            return await user_items(session_id)

        async def forking(*args):
            await type_once()
            return await fork(*args)

        inbox.user_items, store.fork_session = reading, forking
        await fork_session(app)
        assert sent and app.session_id != source
        assert await user_items(source) == []
        await _wait_for(pilot, lambda: _queued(app) == ["typed early"])

    running(scenario)


def test_quitting_while_history_loads_is_clean(running, monkeypatch: pytest.MonkeyPatch) -> None:
    released = asyncio.Event()

    async def scenario(app, pilot, registry) -> None:
        registry.gate.set()
        await _wait_for(pilot, lambda: not app._busy)
        store = app._agent.persistence
        load_resume, reading = store.load_resume, asyncio.Event()

        async def slow(**kwargs):
            loaded = await load_resume(**kwargs)
            reading.set()
            await released.wait()
            return loaded

        close_all = app._close_all

        async def closing() -> None:
            await close_all()
            released.set()
            await asyncio.sleep(0.05)

        monkeypatch.setattr(store, "load_resume", slow)
        monkeypatch.setattr(app, "_close_all", closing)
        app.load_session_history()
        await reading.wait()

    running(scenario)


def test_reload_with_slow_mcp_close_keeps_follow_up_queue_working(
    running, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario(app, pilot, registry) -> None:
        registry.gate.set()
        await _wait_for(pilot, lambda: not app._busy)

        mcp_release = asyncio.Event()

        async def stalled_aclose() -> None:
            await mcp_release.wait()

        monkeypatch.setattr(app._agent.mcp, "aclose", stalled_aclose)

        reloaded_registry = GatedRegistry()
        reloaded_registry.namespaces = lambda: ()  # type: ignore[attr-defined]

        def fake_build_agent(**kwargs) -> CodingAgent:
            return CodingAgent(
                registry=reloaded_registry,
                model_id="fake:test",
                workspace=kwargs["workspace"],
                sink=kwargs["sink"],
                session_id=kwargs["session_id"],
                config=CodingAgentConfig(learning=LearningConfig(enabled=False), unattended=True),
            )

        monkeypatch.setattr("coding_agent.tui.commands.build_agent", fake_build_agent)

        await reload_project(app)

        await _send(app, pilot, PROMPT)
        await _wait_for(pilot, lambda: len(reloaded_registry.calls) == 1)
        await _send(app, pilot, "queued after reload")
        reloaded_registry.gate.set()
        await _wait_for(pilot, lambda: len(reloaded_registry.calls) == 3 and not app._busy)
        assert _user_texts(reloaded_registry.calls[-1])[-2:] == [PROMPT, "queued after reload"]
        assert not app._pending_inputs
        mcp_release.set()

    running(scenario)


def test_failed_reload_restores_previous_inbox_dispatcher(
    running, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario(app, pilot, registry) -> None:
        registry.gate.set()
        await _wait_for(pilot, lambda: not app._busy)

        previous = app._agent
        previous_config = app.config
        previous_model_options = app._model_options
        previous_session_id = app.session_id
        previous_model_id = app._ui_state.model_id
        previous_context_limit = app._ui_state.metrics.context_limit
        registry.namespaces = lambda: ()  # type: ignore[attr-defined]
        closed_registries: list[bool] = []

        async def _aclose() -> None:
            closed_registries.append(True)

        registry.aclose = _aclose  # type: ignore[attr-defined]

        def fake_build_agent(**kwargs) -> CodingAgent:
            return CodingAgent(
                registry=registry,
                model_id="fake:reloaded",
                workspace=kwargs["workspace"],
                sink=kwargs["sink"],
                session_id="reloaded-session",
                config=CodingAgentConfig(learning=LearningConfig(enabled=False), unattended=True),
            )

        def fail_caches() -> None:
            raise RuntimeError("boom during reload")

        monkeypatch.setattr("coding_agent.tui.commands.build_agent", fake_build_agent)
        monkeypatch.setattr(app, "invalidate_workspace_caches", fail_caches)

        await reload_project(app)
        assert app._agent is previous
        assert app.config is previous_config
        assert app._model_options == previous_model_options
        assert app.session_id == previous_session_id
        assert app._ui_state.model_id == previous_model_id
        assert app._ui_state.metrics.context_limit == previous_context_limit
        assert closed_registries == [True]
        assert previous.harness.inbox._dispatcher is not None and not previous.harness.inbox._dispatcher.done()

    running(scenario)


def test_mcp_stop_returns_when_cancelled_task_swallows_cancellation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from coding_agent.config.config import McpServerConfig
    from core_harness.mcp_client.manager import McpConnection

    async def main() -> None:
        conn = McpConnection(
            "stuck",
            McpServerConfig(type="http", url="https://example.invalid/mcp"),
            workspace=tmp_path,
            logs=tmp_path,
            auth_root=tmp_path,
            oauth_port=0,
            on_change=lambda _status: asyncio.sleep(0),
            opener=lambda _url: False,
        )
        release = asyncio.Event()

        async def stubborn() -> None:
            while not release.is_set():
                try:
                    await release.wait()
                except asyncio.CancelledError:
                    continue

        conn._task = asyncio.create_task(stubborn())
        conn._stop = asyncio.Event()

        orig_wait_for = asyncio.wait_for
        orig_wait = asyncio.wait

        async def fast_wait_for(aw, timeout):
            return await orig_wait_for(aw, 0.05 if timeout == 10 else timeout)

        async def fast_wait(fs, *, timeout=None, **kwargs):
            return await orig_wait(fs, timeout=0.05 if timeout == 5 else timeout, **kwargs)

        monkeypatch.setattr("core_harness.mcp_client.manager.asyncio.wait_for", fast_wait_for)
        monkeypatch.setattr("core_harness.mcp_client.manager.asyncio.wait", fast_wait)

        await orig_wait_for(conn.stop(), timeout=1.0)
        release.set()

    asyncio.run(main())
