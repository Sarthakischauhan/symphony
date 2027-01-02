"""Session titles are generated once, bounded, tool-free, and persisted."""

from __future__ import annotations

import asyncio
import json

from coding_agent.addons.persistence.jsonl import JsonlPersistence
from coding_agent.agent import CodingAgent
from coding_agent.config.config import CodingAgentConfig, LearningConfig
from coding_agent.runtime.title import TITLE_SYSTEM_PROMPT, SessionTitle, clean_title
from core_ai.types import Message, StreamEvent

from core_harness import EventSink, HarnessResult

SESSION_ID = "12345678-1234-1234-1234-123456789abc"


def result(answer="Fixed the parser. Tests passed."):
    return HarnessResult(output_text=answer, messages=[
        Message(role="system", content="PRIVATE SYSTEM"),
        Message(role="user", content="OLD USER"),
        Message(role="user", content="Fix parser; api_key=sk-abcdef123456789"),
        Message(role="tool", tool_call_id="id", content="PRIVATE TOOL OUTPUT"),
        Message(role="assistant", content=answer),
    ])


class Registry:
    def __init__(self, events=None):
        self.events = events if events is not None else [
            StreamEvent(type="text_delta", delta='\n  "Parser fix; tests pass."\n'),
            StreamEvent(type="done"),
        ]
        self.requests = []

    async def stream(self, model_id, messages, tools=None, **kwargs):
        if messages[0].content != TITLE_SYSTEM_PROMPT:
            yield StreamEvent(type="text_delta", delta="Fixed parser.")
            yield StreamEvent(type="done")
            return
        self.requests.append((model_id, messages, tools, kwargs))
        for event in self.events:
            yield event

    async def aclose(self):
        pass


class Sink(EventSink):
    def __init__(self):
        super().__init__()
        self.seen = []

    async def deliver(self, event_type, payload):
        self.seen.append((event_type, payload))


def test_title_call_is_bounded_tool_free_and_sanitized():
    async def run():
        registry = Registry()
        titles = SessionTitle(registry)
        saved, emitted = [], []

        async def save(title: str) -> None:
            saved.append(title)

        async def emit(kind: str, payload: dict) -> None:
            emitted.append((kind, payload))

        titles.schedule(
            result(), model_id="fake:test", session_id="s1",
            current=lambda: True, save=save, emit=emit,
        )
        await titles._task

        model, messages, tools, settings = registry.requests[0]
        assert model == "fake:test" and tools == []
        assert settings["max_output_tokens"] == 64
        assert messages[0].content == TITLE_SYSTEM_PROMPT
        evidence = json.loads(messages[1].content)
        assert "PRIVATE" not in str(evidence) and "OLD" not in str(evidence)
        assert "sk-abcdef" not in str(evidence)
        assert saved == ["Parser fix; tests pass"]
        assert emitted == [("session_title", {"session_id": "s1", "title": "Parser fix; tests pass"})]

    asyncio.run(run())


def test_incomplete_or_stale_title_output_is_ignored():
    async def run():
        registry = Registry(events=[
            StreamEvent(type="text_delta", delta="Tool title"),
            StreamEvent(type="incomplete"),
        ])
        titles = SessionTitle(registry)
        saved = []

        async def save(title: str) -> None:
            saved.append(title)

        async def emit(kind: str, payload: dict) -> None:
            pass

        titles.schedule(
            result(), model_id="fake:test", session_id="s1",
            current=lambda: False, save=save, emit=emit,
        )
        await titles._task
        assert not saved

        titles.schedule(
            result(), model_id="fake:test", session_id="s1",
            current=lambda: True, save=save, emit=emit,
        )
        await titles._task
        assert not saved

    asyncio.run(run())


def test_clean_title_strips_controls_and_quotes():
    assert clean_title('\t"Parser fix."\n') == "Parser fix"
    assert clean_title("  " + "word " * 40) != ""
    assert len(clean_title("word " * 40)) <= 60


def test_agent_schedules_title_once_and_persists_it(tmp_path):
    async def run():
        registry = Registry()
        sink = Sink()
        store = JsonlPersistence(tmp_path / "sessions")
        agent = CodingAgent(
            registry=registry, model_id="fake:test", workspace=tmp_path, tools=[],
            config=CodingAgentConfig(learning=LearningConfig(enabled=False)),
            sink=sink, persistence=store,
        )
        first = await agent.run("Fix parser")
        assert store.title_generated(agent.session_id) is False

        agent.schedule_session_title(first, idle=lambda: True)
        await agent.session_title._task

        assert store.title_generated(agent.session_id) is True
        assert store.session_title(agent.session_id) == "Parser fix; tests pass"
        titles = [body for kind, body in sink.seen if kind == "session_title"]
        assert len(titles) == 1
        assert titles[0]["session_id"] == agent.session_id
        assert titles[0]["title"] == "Parser fix; tests pass"

        requests = len(registry.requests)
        agent.schedule_session_title(first, idle=lambda: True)
        await asyncio.sleep(0)
        assert len(registry.requests) == requests, "a generated title is never replaced"
        await agent.shutdown()

    asyncio.run(run())


def test_generated_title_survives_saves_and_is_listed(tmp_path):
    async def run():
        store = JsonlPersistence(tmp_path)
        await store.save_conversation(
            session_id=SESSION_ID,
            messages=[Message(role="user", content="Fix parser")],
        )
        assert store.title_generated(SESSION_ID) is False
        assert store.session_title(SESSION_ID) == "Fix parser"

        store.set_title(SESSION_ID, "Parser fix")
        await store.save_conversation(
            session_id=SESSION_ID,
            messages=[Message(role="user", content="Fix parser"),
                      Message(role="assistant", content="Fixed")],
        )

        assert store.title_generated(SESSION_ID) is True
        assert store.session_title(SESSION_ID) == "Parser fix"
        sessions = await store.list_sessions()
        assert sessions[0].first_message == "Parser fix"

    asyncio.run(run())
