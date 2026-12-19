from __future__ import annotations

import asyncio
from pathlib import Path

from coding_agent.addons.compaction.prompts import COMPACTION_SYSTEM_PROMPT
from coding_agent.addons.heap.store import HEAP_FILE, JsonlContextHeap, read_heap
from coding_agent.config.config import CodingAgentConfig, CompactionConfig, LearningConfig
from coding_agent.tools.recall import RecallTool
from coding_agent.tools.toolset import build_tools
from core_ai.types import Message, StreamEvent

from coding_agent import CodingAgent
from core_harness import HEAP_NOTICE_MARK, ContextHeap, EventSink


def test_jsonl_heap_appends_and_reloads(tmp_path: Path) -> None:
    heap = JsonlContextHeap(tmp_path / "s1")
    archived = heap.archive([Message(role="user", content="rename the parser module")], scope="a", turn=1)
    note = heap.note("parser lives in core_ai/parse.py", scope="note", turn=1)

    reloaded = JsonlContextHeap(tmp_path / "s1")
    assert reloaded.entries == (*archived, note)
    assert reloaded.search("parser")[0].entry == note
    assert read_heap(tmp_path / "s1" / HEAP_FILE) == [*archived, note]


def test_jsonl_heap_rebinds_to_another_session_and_skips_bad_lines(tmp_path: Path) -> None:
    other = tmp_path / "s2"
    other.mkdir()
    (other / HEAP_FILE).write_text(
        '{"id": "h1", "kind": "note", "scope": "note", "epoch": 0, "turn": 0, "role": "note", "text": "kept"}\n'
        "not json\n\n",
        encoding="utf-8",
    )
    heap = JsonlContextHeap(tmp_path / "s1")
    heap.note("first session only", scope="note", turn=0)
    heap.bind(other)
    assert [entry.text for entry in heap.entries] == ["kept"]
    heap.bind(None)
    assert heap.entries == () and heap.path is None
    heap.note("in memory", scope="note", turn=0)
    assert not (tmp_path / "s1" / HEAP_FILE).read_text(encoding="utf-8").count("in memory")


def test_recall_tool_searches_gets_and_notes(tmp_path: Path) -> None:
    heap = ContextHeap()
    heap.archive([Message(role="tool", content="Traceback: KeyError 'session_id' in loop.py", tool_call_id="x")],
                 scope="a", turn=2)
    tool = RecallTool(tmp_path, heap=heap)

    hit = tool.run(action="search", query="KeyError session_id")
    assert hit.startswith("[h1] compaction #1 · tool") and "KeyError" in hit
    assert tool.run(action="get", id="h1").endswith("Traceback: KeyError 'session_id' in loop.py")
    assert tool.run(action="note", text="loop.py needs session_id threaded through") == "saved note h2"
    assert tool.run(action="search", query="threaded", kind="note").startswith("[h2] note · note")
    assert tool.run(action="search", query="nothing-matches").startswith("no heap entries match")
    assert tool.run(action="search").startswith("error:")
    assert tool.run(action="get", id="h99").startswith("error:")
    assert tool.run(action="note", text=" ").startswith("error:")
    assert RecallTool(tmp_path).run(action="search", query="x").startswith("error:")


def test_build_tools_includes_recall_only_with_a_heap(tmp_path: Path) -> None:
    heap = ContextHeap()
    with_heap = {tool.name: tool for tool in build_tools(tmp_path, heap=heap)}
    assert isinstance(with_heap["recall"], RecallTool) and with_heap["recall"].heap is heap
    assert "recall" not in {tool.name for tool in build_tools(tmp_path)}


class SummaryRegistry:
    def __init__(self) -> None:
        self.calls: list[list[Message]] = []

    async def stream(self, model_id: str, messages: list[Message], tools: list[dict], **kwargs: object):
        if messages and messages[0].content == COMPACTION_SYSTEM_PROMPT:
            yield StreamEvent(type="text_delta", delta="- earlier asks handled")
            yield StreamEvent(type="done")
            return
        self.calls.append(list(messages))
        yield StreamEvent(type="text_delta", delta="done")
        yield StreamEvent(type="usage", prompt_tokens=10, completion_tokens=1, total_tokens=11)
        yield StreamEvent(type="done")


def _agent(tmp_path: Path, registry: SummaryRegistry, *, heap: bool = True) -> CodingAgent:
    config = CodingAgentConfig(learning=LearningConfig(enabled=False), compaction=CompactionConfig(heap=heap))
    config = config.model_copy(update={"harness": config.harness.model_copy(update={
        "context_limits": {"fake:test-model": 100}, "context_compact_ratio": 0.8,
        "context_reserve_tokens": 0, "compaction_keep_recent_tools": 2,
    })})
    return CodingAgent(registry=registry, model_id="fake:test-model",  # type: ignore[arg-type]
                       workspace=tmp_path, sink=EventSink(), config=config)


def test_coding_agent_archives_compacted_turns_to_session_heap(tmp_path: Path) -> None:
    registry = SummaryRegistry()
    agent = _agent(tmp_path, registry)
    assert "recall" in agent.harness.tools and agent.harness.state.heap is agent.heap

    async def run() -> None:
        history = [Message(role="user", content=f"old message {index} about the tokenizer " * 8) for index in range(6)]
        await agent.persistence.save_conversation(session_id=agent.session_id, messages=history)
        await agent.run("new request")

    asyncio.run(run())

    assert agent.heap is not None and agent.heap.path is not None
    assert agent.heap.path.parent.name == agent.session_id
    saved = read_heap(agent.heap.path)
    assert saved == list(agent.heap.entries)
    assert any(entry.kind == "summary" for entry in saved)
    assert agent.heap.search("old message 2 tokenizer")
    assert any(HEAP_NOTICE_MARK in str(message.content) for message in registry.calls[0])


def test_coding_agent_without_heap_has_no_recall(tmp_path: Path) -> None:
    agent = _agent(tmp_path, SummaryRegistry(), heap=False)
    assert agent.heap is None and agent.harness.state.heap is None
    assert "recall" not in agent.harness.tools
    assert not any(addon.name == "context_heap" for addon in agent.harness.addons)


def test_child_addons_share_the_parent_heap(tmp_path: Path) -> None:
    agent = _agent(tmp_path, SummaryRegistry())
    child_addons = agent._spawn_child_config().addon_factory(agent.harness)
    heap_addons = [addon for addon in child_addons if addon.name == "context_heap"]
    assert len(heap_addons) == 1 and heap_addons[0].heap is agent.heap


def test_recall_reads_offloaded_tool_results(tmp_path: Path) -> None:
    heap = ContextHeap()
    entry = heap.offload("full pytest log\nFAILED test_auth", scope="a", turn=1, tool_name="bash",
                         ref="bash command=pytest")
    tool = RecallTool(tmp_path, heap=heap)
    assert tool.run(action="get", id=entry.id) == f"[{entry.id}] offloaded · tool[bash] bash command=pytest\n" \
                                                   "full pytest log\nFAILED test_auth"
    assert tool.run(action="search", query="FAILED test_auth", kind="offload").startswith(f"[{entry.id}] offloaded")


def test_product_defaults_offload_at_forty_percent_and_summarize_at_eighty() -> None:
    harness = CodingAgentConfig().harness
    assert (harness.context_offload_ratio, harness.context_offload_target_ratio) == (0.4, 0.15)
    assert harness.context_offload_ceiling_tokens == 128_000
    assert harness.context_compact_ratio == 0.8
    assert (harness.context_reserve_tokens, harness.context_growth_turns) == (16_000, 3)
