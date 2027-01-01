from __future__ import annotations

import asyncio
from pathlib import Path

from coding_agent.config.config import CodingAgentConfig, LearningConfig
from coding_agent.tui.app import CodingAgentApp
from coding_agent.tui.composer import PromptInput
from coding_agent.tui.transcript import Notice, UserMessage
from core_ai.content import text_from_content
from scripted_registry import ScriptedRegistry

from coding_agent import CodingAgent
from core_harness import Interrupt, parse_envelope

PROMPT = "build it"
RUN_ENDED = "run-ended"


class GatedRegistry(ScriptedRegistry):
    """Answers only once the gate opens, so a run can be cancelled while it is going."""

    def __init__(self) -> None:
        super().__init__({PROMPT: [[("bash", {"command": "echo ok"})]]})
        self.gate = asyncio.Event()

    async def stream(self, model_id, messages, tools=None, **kwargs):
        if len(self.calls) == 0:
            self.calls.append(list(messages))
            await self.gate.wait()
            self.calls.pop()
        async for event in super().stream(model_id, messages, tools, **kwargs):
            yield event


def _agent(app: CodingAgentApp, workspace: Path, on_close: str) -> tuple[CodingAgent, ScriptedRegistry]:
    command = {
        "command": f"until [ -e {RUN_ENDED} ]; do sleep 0.02; done; echo built-ok",
        "background": True,
    }
    if on_close:
        command["on_close"] = on_close
    registry = ScriptedRegistry({PROMPT: [[("bash", command)]]})
    agent = CodingAgent(
        registry=registry,
        model_id="fake:test",
        workspace=workspace,
        sink=app.sink,
        config=CodingAgentConfig(learning=LearningConfig(enabled=False), unattended=True),
    )
    return agent, registry


def _bodies(messages: list) -> list[str]:
    texts = [text_from_content(message.content) for message in messages if message.role == "user"]
    return [parsed[1] for text in texts if (parsed := parse_envelope(text)) is not None]


async def _wait_for(pilot, condition) -> None:
    for _ in range(250):
        if condition():
            return
        await pilot.pause(0.02)
    raise AssertionError("condition not reached")


async def _submit(app: CodingAgentApp, pilot) -> None:
    prompt = app.query_one("#prompt", PromptInput)
    prompt.load_text(PROMPT)
    await pilot.press("enter")


async def _finish_job_after_run(app: CodingAgentApp, pilot, registry: ScriptedRegistry, workspace: Path) -> None:
    await _wait_for(pilot, lambda: len(registry.calls) == 2 and not app._busy)
    (workspace / RUN_ENDED).touch()


def _notices(app: CodingAgentApp) -> list[str]:
    return [notice.message_text for notice in app.query(Notice)]


def test_waking_job_continues_the_idle_session_in_the_tui(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    app = CodingAgentApp(workspace=tmp_path)

    async def run() -> None:
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            agent, registry = _agent(app, tmp_path, "wake")
            app._agent = agent
            app.session_id = agent.session_id
            agent.harness.inbox.serve(app)
            await _submit(app, pilot)
            await _finish_job_after_run(app, pilot, registry, tmp_path)
            await _wait_for(pilot, lambda: len(registry.calls) == 3 and not app._busy)
            await pilot.pause(0.2)
            assert len(registry.calls) == 3
            [woken] = _bodies(registry.calls[2])
            assert "exit=0" in woken and "built-ok" in woken
            assert [row.message_text for row in app.query(UserMessage)] == [PROMPT]
            notices = _notices(app)
            assert any(text.endswith("exited 0 · continuing automatically") for text in notices)
            assert "Background work finished · continuing" in notices
            assert (await agent.harness.inbox.stats()).delivered == 1
            await agent.harness.inbox.close()

    asyncio.run(run())


def test_notify_job_waits_for_the_next_message_in_the_tui(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    app = CodingAgentApp(workspace=tmp_path)

    async def run() -> None:
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            agent, registry = _agent(app, tmp_path, "")
            app._agent = agent
            app.session_id = agent.session_id
            agent.harness.inbox.serve(app)
            await _submit(app, pilot)
            await _finish_job_after_run(app, pilot, registry, tmp_path)
            await _wait_for(pilot, lambda: any("delivered with the next turn" in text for text in _notices(app)))
            await pilot.pause(0.2)
            assert len(registry.calls) == 2 and not app._busy
            assert "Background work finished · continuing" not in _notices(app)
            assert (await agent.harness.inbox.stats()).pending == 1
            await agent.harness.inbox.close()

    asyncio.run(run())


def test_held_user_message_shows_the_paused_notice(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    app = CodingAgentApp(workspace=tmp_path)

    async def run() -> None:
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            registry = GatedRegistry()
            agent = CodingAgent(
                registry=registry, model_id="fake:test", workspace=tmp_path, sink=app.sink,
                config=CodingAgentConfig(learning=LearningConfig(enabled=False), unattended=True),
            )
            app._agent = agent
            app.session_id = agent.session_id
            agent.harness.inbox.serve(app)
            await _submit(app, pilot)
            await _wait_for(pilot, lambda: len(registry.calls) == 1)
            prompt = app.query_one("#prompt", PromptInput)
            prompt.load_text("queued while running")
            await pilot.press("enter")
            await pilot.pause(0.2)
            agent.harness.submit(Interrupt("user_cancel"))
            await _wait_for(pilot, lambda: not app._busy)
            await _wait_for(pilot, lambda: any("automatic follow-up paused" in text for text in _notices(app)))
            waiting = [text for text in _notices(app) if "automatic follow-up paused" in text]
            assert waiting == [
                "Your message is waiting · automatic follow-up paused because the last run was "
                "cancelled; send a message to continue"
            ]
            await agent.harness.inbox.close()

    asyncio.run(run())
