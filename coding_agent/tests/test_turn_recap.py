"""Interactive turn recaps are bounded, isolated, and subordinate to foreground runs."""
from __future__ import annotations

import asyncio
import json

import pytest
from coding_agent.agent import CodingAgent
from coding_agent.config.config import CodingAgentConfig, LearningConfig
from coding_agent.runtime.recap import RECAP_IDLE_SECONDS, RECAP_MAX_CHARS, RECAP_SYSTEM_PROMPT, TurnRecap
from coding_agent.tui.history import _history_widgets
from coding_agent.tui.transcript import RunSummary
from core_ai.types import Message, StreamEvent

from core_harness import HarnessResult


@pytest.fixture(autouse=True)
def immediate_recap(monkeypatch):
    monkeypatch.setattr("coding_agent.runtime.recap.RECAP_IDLE_SECONDS", 0)


def result(answer="Fixed the parser. Tests passed."):
    return HarnessResult(output_text=answer, messages=[
        Message(role="system", content="PRIVATE SYSTEM"),
        Message(role="user", content="OLD USER"),
        Message(role="assistant", content="OLD ASSISTANT"),
        Message(role="user", content="Fix parser; api_key=sk-abcdef123456789"),
        Message(role="tool", tool_call_id="id", content="PRIVATE TOOL OUTPUT"),
        Message(role="assistant", content=answer),
    ])


class Registry:
    def __init__(self, *, blocked=False, events=None):
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        if not blocked:
            self.release.set()
        self.events = events if events is not None else [
            StreamEvent(type="text_delta", delta="Parser fixed; tests passed."),
            StreamEvent(type="done"),
        ]
        self.requests = []
        self.active = 0
        self.foreground = 0
        self.closed = False

    async def stream(self, model_id, messages, tools=None, **kwargs):
        if messages[0].content != RECAP_SYSTEM_PROMPT:
            assert not self.active, "foreground started before recap ended"
            self.foreground += 1
            yield StreamEvent(type="text_delta", delta="Fixed parser.")
            yield StreamEvent(type="done")
            return
        self.requests.append((model_id, messages, tools, kwargs))
        self.active += 1
        self.started.set()
        try:
            await self.release.wait()
            for event in self.events:
                yield event
        finally:
            self.active -= 1

    async def aclose(self):
        assert not self.active
        self.closed = True


def test_recap_idle_interval_is_five_minutes():
    assert RECAP_IDLE_SECONDS == 300


def test_recap_delay_restarts_after_background_continuation(monkeypatch, tmp_path):
    async def run():
        monkeypatch.setattr("coding_agent.runtime.recap.RECAP_IDLE_SECONDS", 0.1)
        registry = Registry()
        agent = CodingAgent(registry=registry, model_id="fake:test", workspace=tmp_path,
                            tools=[], config=CodingAgentConfig(learning=LearningConfig(enabled=False)))
        first = await agent.run("first")
        agent.schedule_turn_recap(first, idle=lambda: True)
        await asyncio.sleep(0.06)
        assert not registry.requests
        await agent.run(None)
        second = result("Background work finished.")
        agent.schedule_turn_recap(second, idle=lambda: True)
        await asyncio.sleep(0.06)
        assert not registry.requests
        await asyncio.wait_for(agent.turn_recap._task, timeout=1)
        assert len(registry.requests) == 1
        await agent.shutdown()

    asyncio.run(run())


def test_recap_is_bounded_tool_free_and_deduplicated():
    async def run():
        registry = Registry()
        recap = TurnRecap(registry)
        emitted = []

        async def emit(kind, payload):
            emitted.append((kind, payload))

        kwargs = dict(model_id="fake:test", idle=lambda: True, emit=emit)
        recap.schedule(result(), **kwargs)
        recap.schedule(result(), **kwargs)
        await recap._task
        recap.schedule(result(), **kwargs)
        await asyncio.sleep(0)
        assert len(registry.requests) == len(emitted) == 1
        model, messages, tools, settings = registry.requests[0]
        assert model == "fake:test" and tools == []
        assert settings["max_output_tokens"] == 1024
        assert len(messages) == 2
        evidence = json.loads(messages[1].content)
        assert "PRIVATE" not in str(evidence) and "OLD" not in str(evidence)
        assert "sk-abcdef" not in str(evidence)
        assert emitted == [("run_summary", {
            "label": "Turn recap", "kind": "turn_recap", "summary": "Parser fixed; tests passed.",
        })]

    asyncio.run(run())


def test_recap_waits_for_idle_and_rechecks_before_delivery():
    async def run():
        registry = Registry(blocked=True)
        recap = TurnRecap(registry)
        emitted = []
        idle = False

        async def emit(*args):
            emitted.append(args)

        kwargs = dict(model_id="fake:test", idle=lambda: idle, emit=emit)
        recap.schedule(result(), **kwargs)
        await asyncio.sleep(0)
        assert not registry.requests
        idle = True
        recap.schedule(result(), **kwargs)
        await registry.started.wait()
        idle = False
        registry.release.set()
        await recap._task
        assert not emitted

    asyncio.run(run())


@pytest.mark.parametrize("events,expected", [
    ([StreamEvent(type="text_delta", delta="old"),
      StreamEvent(type="retry", retry_resets_stream=True),
      StreamEvent(type="text_delta", delta="new"), StreamEvent(type="done")], "new"),
    ([StreamEvent(type="text_delta", delta="x" * 700), StreamEvent(type="done")], "x" * (RECAP_MAX_CHARS - 3) + "..."),
    ([StreamEvent(type="text_delta", delta="unfinished")], None),
    ([StreamEvent(type="text_delta", delta="partial"), StreamEvent(type="incomplete"),
      StreamEvent(type="done")], None),
    ([StreamEvent(type="toolcall_start"), StreamEvent(type="done")], None),
    ([StreamEvent(type="done")], None),
])
def test_recaps_handle_retry_bounds_and_incomplete_output(events, expected):
    async def run():
        recap = TurnRecap(Registry(events=events))
        emitted = []

        async def emit(kind, payload):
            emitted.append(payload["summary"])

        recap.schedule(result(), model_id="fake:test", idle=lambda: True, emit=emit)
        await recap._task
        assert emitted == ([expected] if expected is not None else [])

    asyncio.run(run())


@pytest.mark.parametrize("supersede", ["run", "session", "shutdown"])
def test_agent_cancels_stale_recap(supersede, tmp_path):
    async def run():
        registry = Registry(blocked=True)
        agent = CodingAgent(registry=registry, model_id="fake:test", workspace=tmp_path,
                            tools=[], config=CodingAgentConfig(learning=LearningConfig(enabled=False)))
        first = await agent.run("first")
        agent.schedule_turn_recap(first, idle=lambda: True)
        await registry.started.wait()
        if supersede == "run":
            await agent.run("second")
            assert registry.foreground == 2
        elif supersede == "session":
            agent.bind_session("new-session")
            await agent.turn_recap.stop()
        else:
            await agent.shutdown()
        assert not registry.active
        assert not [event for event in agent.sink.events if event.payload.get("kind") == "turn_recap"]
        await agent.shutdown()

    asyncio.run(run())


def test_recap_is_journaled_after_completion_but_not_in_model_history(tmp_path):
    async def run():
        registry = Registry()
        agent = CodingAgent(registry=registry, model_id="fake:test", workspace=tmp_path,
                            tools=[], config=CodingAgentConfig(learning=LearningConfig(enabled=False)))
        first = await agent.run("first")
        agent.schedule_turn_recap(first, idle=lambda: True)
        await agent.turn_recap._task
        events = await agent.persistence.load_events(session_id=agent.session_id)
        completed = next(payload for kind, payload in events if kind == "run_completed")
        recap = next(payload for kind, payload in events if payload.get("kind") == "turn_recap")
        assert recap["run_id"] == completed["run_id"]
        assert recap["seq"] > completed["seq"]
        messages = await agent.persistence.load_conversation(session_id=agent.session_id)
        assert not any("Parser fixed; tests passed." in str(m.content) for m in messages)
        widgets = _history_widgets(messages, events)
        assert widgets[-1].kind is RunSummary
        assert widgets[-1].args == ("Parser fixed; tests passed.",)
        await agent.shutdown()

    asyncio.run(run())


def test_disabled_recap_makes_no_request(tmp_path):
    async def run():
        registry = Registry()
        agent = CodingAgent(registry=registry, model_id="fake:test", workspace=tmp_path,
                            tools=[], config=CodingAgentConfig(recap_enabled=False, learning=LearningConfig(enabled=False)))
        first = await agent.run("first")
        agent.schedule_turn_recap(first, idle=lambda: True)
        await asyncio.sleep(0)
        assert not registry.requests
        await agent.shutdown()

    asyncio.run(run())


def test_history_places_recap_on_exact_answer_even_when_answer_repeats():
    messages = [
        Message(role="user", content="first"),
        Message(role="assistant", content="Done."),
        Message(role="user", content="second"),
        Message(role="assistant", content="Done."),
    ]
    events = [
        ("run_completed", {"run_id": "first", "output_text": "Done."}),
        ("run_completed", {"run_id": "second", "output_text": "Done."}),
        ("run_summary", {"kind": "turn_recap", "run_id": "first", "message_index": 1, "summary": "First task done."}),
        ("run_summary", {"kind": "turn_recap", "run_id": "second", "message_index": 3, "summary": "Second task done."}),
    ]
    rows = _history_widgets(messages, events)
    assert [row.kind.__name__ for row in rows] == [
        "UserMessage", "AssistantMessage", "UserMessage", "AssistantMessage", "RunSummary",
    ]
    assert rows[-1].args == ("Second task done.",)


def test_recap_timeout_is_silent_and_closes_stream(monkeypatch):
    async def run():
        monkeypatch.setattr("coding_agent.runtime.recap.RECAP_TIMEOUT_SECONDS", .01)
        registry = Registry(blocked=True)
        recap = TurnRecap(registry)
        emitted = []

        async def emit(*args):
            emitted.append(args)

        recap.schedule(result(), model_id="fake:test", idle=lambda: True, emit=emit)
        await asyncio.wait_for(recap._task, timeout=1)
        assert not registry.active and not emitted

    asyncio.run(run())
