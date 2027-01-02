"""Compaction in the coding agent: the mounted compactor, /compact, and reading old turns back."""

from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path
from typing import Any

import pytest
from coding_agent.addons.persistence.jsonl import JsonlPersistence
from coding_agent.config.config import CodingAgentConfig, LearningConfig, ReadFileConfig
from coding_agent.config.prompts import SUBAGENT_SYSTEM_PROMPT, SYSTEM_PROMPT
from coding_agent.runtime.default_addons import default_addons
from coding_agent.tools.read_file import ReadFileTool
from core_ai.types import Message, StreamEvent
from scripted_registry import ScriptedRegistry

from coding_agent import CodingAgent
from core_harness import (
    COMPACTED_CONTEXT_MARK,
    SUMMARY_PROMPT,
    CompactionAddon,
    EventSink,
    HarnessConfig,
    InferenceCompactor,
    estimate_prompt_tokens,
)


class StubRegistry:

    def __init__(self, narrative: str = "- fixed the retry helper") -> None:
        self.narrative = narrative
        self.calls: list[dict[str, Any]] = []

    async def stream(self, model_id, messages, tools=None, **kwargs):
        self.calls.append({"model_id": model_id, "messages": list(messages), "tools": tools})
        yield StreamEvent(type="text_delta", delta=self.narrative)
        yield StreamEvent(type="done")


def test_default_addons_mount_one_compactor_with_the_configured_limits(tmp_path: Path) -> None:
    store = JsonlPersistence(tmp_path / "sessions")
    addons = default_addons(
        persistence=store,
        harness_config=HarnessConfig(compaction_keep_recent_tools=6, context_target_tokens=9_000),
        include_subagent=False,
    )

    (compaction,) = [addon for addon in addons if isinstance(addon, CompactionAddon)]
    assert (compaction.keep_recent_tools, compaction.target_tokens) == (6, 9_000)
    assert compaction.history is not None
    assert compaction.history("abc") == str(store.session_dir("abc") / "messages.jsonl")


def test_both_prompts_explain_summaries_and_the_history_file() -> None:
    for prompt in (SYSTEM_PROMPT, SUBAGENT_SYSTEM_PROMPT):
        assert COMPACTED_CONTEXT_MARK in prompt
        assert "history file" in prompt


def test_old_turns_can_be_found_and_read_with_the_agents_own_tools(tmp_path: Path) -> None:
    (tmp_path / "big.txt").write_text("filler line\n" * 2_600, encoding="utf-8")
    turns = [[("bash", {"command": "echo needle-7731; exit 3"})], *[[("read_file", {"path": "big.txt"})]] * 40]
    registry = ScriptedRegistry({"task": turns})  # type: ignore[arg-type]
    config = CodingAgentConfig(learning=LearningConfig(enabled=False), unattended=True)
    config.harness.context_limits = {"fake:test-model": 100_000}
    agent = CodingAgent(registry=registry, model_id="fake:test-model", workspace=tmp_path,  # type: ignore[arg-type]
                        sink=EventSink(), config=config)

    async def call(name: str, **arguments: Any) -> str:
        activity = {"verb": "Looking", "reason": "test"}
        return str(await agent.harness.tools[name].execute(sink=agent.sink, args={"activity": activity, **arguments}))

    async def go() -> tuple[str, list[str]]:
        await agent.run("task")
        saved = await agent.persistence.load_conversation(session_id=agent.session_id)
        live = "\n".join(str(message.content) for message in saved)
        assert "[tool:error] CommandFailed: exit=3" not in live
        path = re.search(r"Full history, one JSON message per line: (\S+)", live)
        assert path is not None
        hits = await call("search", query="CommandFailed: exit=3", path=path[1])
        line = int(re.search(r"messages\.jsonl:(\d+):", hits)[1])  # type: ignore[index]
        return await call("read_file", path=path[1], offset=line, limit=1), Path(path[1]).read_text().splitlines()

    found, records = asyncio.run(go())
    assert "needle-7731" in found
    results = [json.loads(line)["message"]["tool_call_id"] for line in records
               if json.loads(line).get("message", {}).get("role") == "tool"]
    assert len(results) == len(set(results)) == 41


def test_a_line_over_the_read_limit_shows_its_start(tmp_path: Path) -> None:
    (tmp_path / "log.jsonl").write_text("short\n" + "é" * 600 + "\nlast\n", encoding="utf-8")
    tool = ReadFileTool(tmp_path, config=ReadFileConfig(max_text_bytes=101))

    text = tool.run("log.jsonl", offset=2)
    assert "é" * 50 in text and "é" * 51 not in text
    assert "line 2 is 1,201 bytes; only its start is shown" in text and "offset=3" in text
    assert "last" in tool.run("log.jsonl", offset=3)
    assert "read again with offset=2 to continue" in tool.run("log.jsonl")


class RecordingCompactor:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def compact(self, messages, *, turn, context_limit, tokens_used, context_left):
        self.calls.append(
            {
                "count": len(messages),
                "turn": turn,
                "context_limit": context_limit,
                "tokens_used": tokens_used,
                "context_left": context_left,
            }
        )
        return [messages[0], Message(role="user", content=f"{COMPACTED_CONTEXT_MARK} stub")]


def _agent(tmp_path: Path, registry: Any, **overrides: Any) -> CodingAgent:
    config = CodingAgentConfig(learning=LearningConfig(enabled=False))
    if overrides:
        config = config.model_copy(update={"harness": config.harness.model_copy(update=overrides)})
    return CodingAgent(
        registry=registry,
        model_id="fake:test-model",
        workspace=tmp_path,
        sink=EventSink(),
        config=config,
        tools=[],
    )


def test_compact_conversation_calls_mounted_compactor_and_persists(tmp_path: Path) -> None:
    agent = _agent(tmp_path, StubRegistry(), context_limits={"fake:test-model": 100_000})
    compactor = RecordingCompactor()
    agent.harness.state.compactor = compactor
    history = [Message(role="system", content="sys")] + [
        Message(role="user", content=f"message {index}") for index in range(5)
    ]

    async def _run() -> tuple[int, int]:
        await agent.persistence.save_conversation(session_id=agent.session_id, messages=history)
        result = await agent.compact_conversation()
        saved = await agent.persistence.load_conversation(session_id=agent.session_id)
        assert len(saved) == 2
        assert str(saved[1].content).startswith(COMPACTED_CONTEXT_MARK)
        return result

    assert asyncio.run(_run()) == (6, 2)
    assert len(compactor.calls) == 1
    call = compactor.calls[0]
    assert call["count"] == 6
    assert call["context_limit"] == 100_000
    assert call["tokens_used"] > 0
    assert call["context_left"] == 100_000 - call["tokens_used"]

    events = {event.event_type: event.payload for event in agent.sink.events}
    assert events["compaction_started"]["manual"] is True
    assert events["compaction_started"]["message_count"] == 6
    completed = events["compaction_completed"]
    assert completed["manual"] is True
    assert completed["message_count_before"] == 6
    assert completed["message_count_after"] == 2
    assert completed["estimated_tokens_before"] > estimate_prompt_tokens(history[1:])
    assert completed["estimated_tokens_after"] > 0
    assert completed["context_limit"] == 100_000


def test_compact_conversation_runs_inference_compactor_by_default(tmp_path: Path) -> None:
    registry = StubRegistry(narrative="- earlier messages numbered 1 to 7")
    agent = _agent(tmp_path, registry, compaction_keep_recent_tools=2)
    history = [Message(role="system", content="old system prompt"), Message(role="user", content="message 0")] + [
        Message(role="assistant", content=f"message {index}") for index in range(1, 12)
    ]

    async def _run() -> list[Message]:
        await agent.persistence.save_conversation(session_id=agent.session_id, messages=history)
        assert await agent.compact_conversation() == (13, 5)
        return await agent.persistence.load_conversation(session_id=agent.session_id)

    saved = asyncio.run(_run())
    assert saved[1].content == "message 0"
    assert "- earlier messages numbered 1 to 7" in str(saved[2].content)
    assert [m.content for m in saved[3:]] == ["message 10", "message 11"]
    assert isinstance(agent.harness.state.compactor, InferenceCompactor)
    (call,) = registry.calls
    assert call["model_id"] == "fake:test-model"
    assert call["messages"][0].content == agent.harness.system_prompt
    assert call["messages"][1:-1] == history[1:]
    assert str(call["messages"][-1].content).startswith(SUMMARY_PROMPT)


def test_compact_conversation_with_nothing_saved_returns_zero(tmp_path: Path) -> None:
    agent = _agent(tmp_path, StubRegistry())
    assert asyncio.run(agent.compact_conversation()) == (0, 0)
    assert agent.sink.events == []


def test_compact_conversation_without_mounted_compactor_raises(tmp_path: Path) -> None:
    agent = _agent(tmp_path, StubRegistry())
    agent.harness.state.compactor = None
    with pytest.raises(RuntimeError, match="No compactor is mounted"):
        asyncio.run(agent.compact_conversation())
