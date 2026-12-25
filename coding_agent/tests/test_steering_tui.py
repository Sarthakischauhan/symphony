from __future__ import annotations

import asyncio
import base64
from pathlib import Path
from typing import Awaitable, Callable

import pytest
from coding_agent.config.config import CodingAgentConfig, LearningConfig
from coding_agent.tui.app import CodingAgentApp
from coding_agent.tui.composer import PromptInput
from coding_agent.tui.images import ImageAttachment
from coding_agent.tui.transcript import UserMessage
from core_ai.content import text_from_content
from scripted_registry import ScriptedRegistry
from textual.pilot import Pilot
from textual.widgets import Button, Static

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
    await pilot.press(key)
    await pilot.pause()


def _row(app: CodingAgentApp) -> str:
    return str(app.query_one("#queued-prompt-text", Static).render())


def _queued(app: CodingAgentApp) -> list[str]:
    return [turn.text for turn in app._queued_turns]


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
                registry = GatedRegistry()
                app._agent = CodingAgent(
                    registry=registry, model_id="fake:test", workspace=tmp_path, sink=app.sink,
                    config=CodingAgentConfig(learning=LearningConfig(enabled=False), unattended=True),
                )
                app.session_id = app._agent.session_id
                await _send(app, pilot, PROMPT)
                await _wait_for(pilot, lambda: len(registry.calls) == 1)
                await scenario(app, pilot, registry)

        asyncio.run(main())

    return run


def test_ctrl_enter_steers_the_active_run(running) -> None:
    async def scenario(app, pilot, registry) -> None:
        await _send(app, pilot, "use bcrypt", "ctrl+enter")
        assert not app._queued_turns
        assert _row(app) == "Steering: use bcrypt"
        assert _user_rows(app) == [PROMPT]
        assert not any(button.display for button in app.query("#queued-prompt-row Button").results(Button))
        registry.gate.set()
        await _wait_for(pilot, lambda: not app._busy)
        assert [_user_texts(call) for call in registry.calls] == [[PROMPT], [PROMPT, "use bcrypt"]]
        assert _user_rows(app) == [PROMPT, "use bcrypt"]
        assert not app.query_one("#queued-prompt-row").display

    running(scenario)


def test_enter_queues_and_enter_again_steers_the_oldest(running) -> None:
    async def scenario(app, pilot, registry) -> None:
        await _send(app, pilot, "first")
        await _send(app, pilot, "second")
        assert _row(app) == "Queued (2): first\n  2. second"
        await pilot.press("enter")
        await pilot.pause()
        assert _row(app) == "Steering: first\nQueued: second"
        registry.gate.set()
        await _wait_for(pilot, lambda: len(registry.calls) == 3 and not app._busy)
        assert [_user_texts(call)[1:] for call in registry.calls] == [[], ["first"], ["first", "second"]]

    running(scenario)


def test_cancelled_run_returns_undelivered_steering_to_the_queue(running) -> None:
    async def scenario(app, pilot, registry) -> None:
        await _send(app, pilot, "later")
        await _send(app, pilot, "use bcrypt", "ctrl+enter")
        await pilot.press("escape", "escape")
        await _wait_for(pilot, lambda: not app._busy)
        assert _queued(app) == ["use bcrypt", "later"]
        assert not app._steering_turns
        registry.gate.set()
        await pilot.press("enter")
        await _wait_for(pilot, lambda: not app._busy and not app._queued_turns)
        assert _user_rows(app) == [PROMPT, "use bcrypt", "later"]

    running(scenario)


def test_steering_that_lands_after_the_last_turn_starts_the_next_run(running) -> None:
    async def scenario(app, pilot, registry) -> None:
        harness = app._agent.harness
        end_run = harness.inbox.end_run

        async def steer_then_end(session_id: str, status: str) -> None:
            if "add tests" not in _user_rows(app) and not app._queued_turns:
                harness.inbox.steer("add tests", session_id, item_id="late")
                app._steering_turns["late"] = late
            await end_run(session_id, status)

        await _send(app, pilot, "add tests")
        late = app.pop_queued_turn()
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
        pasted = "line one\nline two"
        prompt._insert_paste(pasted)
        prompt._images.append(ImageAttachment("[Image 1]", "a.png", "image/png", base64.b64encode(b"x").decode()))
        prompt.insert(" [Image 1]")
        await pilot.press("enter")
        await pilot.pause()
        sent = app._queued_turns[-1]
        assert sent.images and pasted in sent.text

        await pilot.press("up")
        await pilot.pause()
        assert _queued(app) == ["first"]
        assert prompt.text == "[17 chars] [Image 1]"
        await pilot.press("up")
        assert _queued(app) == ["first"]
        await pilot.press("enter")
        await pilot.pause()
        assert app._queued_turns[-1] == sent

        await pilot.press("up")
        await pilot.press("ctrl+u")
        prompt.load_text("")
        await pilot.press("up")
        assert prompt.text == "first" and not app._queued_turns
        registry.gate.set()
        await _wait_for(pilot, lambda: not app._busy)

    running(scenario)


def test_long_queue_is_summarised(running) -> None:
    async def scenario(app, pilot, registry) -> None:
        for number in range(1, 7):
            await _send(app, pilot, f"task {number}")
        assert _row(app).splitlines() == [
            "Queued (6): task 1", "  2. task 2", "  3. task 3", "  4. task 4", "  +2 more",
        ]
        app._queued_turns.clear()
        registry.gate.set()
        await _wait_for(pilot, lambda: not app._busy)

    running(scenario)
