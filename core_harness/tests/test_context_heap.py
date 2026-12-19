from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest
from core_ai.types import Message, StreamEvent

from core_harness import (
    COMPACTED_CONTEXT_MARK,
    HEAP_NOTICE_MARK,
    CompactionAddon,
    ContextHeap,
    ContextHeapAddon,
    CoreHarness,
    HarnessConfig,
    HeapEntry,
    KeepSystemRecentCompactor,
    Tool,
    heap_notice,
)


def _call(call_id: str, name: str, **arguments: Any) -> Message:
    return Message(role="assistant", content="", tool_calls=[
        {"id": call_id, "type": "function", "function": {"name": name, "arguments": json.dumps(arguments)}}])


def test_archive_keeps_full_text_tool_names_and_refs() -> None:
    heap = ContextHeap()
    long_output = "def handler():\n" + "x = 1\n" * 2_000
    dropped = [
        Message(role="user", content="fix the auth bug"),
        _call("c1", "read_file", path="src/auth/session.py"),
        Message(role="tool", content=long_output, tool_call_id="c1"),
        Message(role="user", content=f"{COMPACTED_CONTEXT_MARK}\nold summary"),
    ]
    summary = Message(role="user", content=f"{COMPACTED_CONTEXT_MARK}\nnew summary")
    entries = heap.archive(dropped, scope="agent-1", turn=4, summaries=[summary])

    assert [entry.kind for entry in entries] == ["message", "message", "message", "summary"]
    assert [entry.id for entry in entries] == ["h1", "h2", "h3", "h4"]
    assert {entry.epoch for entry in entries} == {1}
    assert entries[1].text == '→ read_file({"path": "src/auth/session.py"})'
    assert entries[2].text == long_output
    assert entries[2].tool_name == "read_file"
    assert entries[2].ref == "read_file path=src/auth/session.py"
    assert heap.archive(dropped[:1], scope="agent-1", turn=9) == []
    assert heap.archive([Message(role="user", content="next task")], scope="agent-1", turn=9)[0].epoch == 2


def test_search_ranks_matching_entries_and_splits_paths() -> None:
    heap = ContextHeap()
    heap.archive([
        Message(role="user", content="please update the README badges"),
        _call("c1", "bash", command="uv run pytest core_harness/tests/test_loop.py"),
        Message(role="tool", content="FAILED test_loop.py::test_retry - AssertionError: 3 != 4", tool_call_id="c1"),
    ], scope="a", turn=1)

    hits = heap.search("test_retry failure")
    assert hits and hits[0].entry.id == "h3"
    assert heap.search("loop.py")[0].entry.tool_name in {"bash", None}
    assert heap.search("redis") == []
    assert heap.search("") == []
    assert [hit.entry.kind for hit in heap.search("readme", kind="summary")] == []


def test_notes_are_searchable_and_boosted() -> None:
    heap = ContextHeap()
    heap.archive([Message(role="user", content="migration plan for the cache layer")], scope="a", turn=1)
    note = heap.note("cache layer: keep the LRU, drop the TTL", scope="note", turn=1)
    assert heap.search("cache layer")[0].entry == note
    assert heap.notes() == [note]
    with pytest.raises(ValueError):
        heap.note("   ", scope="note", turn=1)


def test_entries_round_trip_through_dicts_and_reject_duplicates() -> None:
    entry = HeapEntry(id="h1", kind="note", scope="s", epoch=0, turn=0, role="note", text="t")
    assert HeapEntry.from_dict(entry.to_dict()) == entry
    assert "tool_name" not in entry.to_dict()
    with pytest.raises(ValueError):
        ContextHeap([entry, entry])


def test_notice_lists_range_and_recent_notes() -> None:
    heap = ContextHeap()
    archived = heap.archive([Message(role="user", content="a"), Message(role="user", content="b")],
                            scope="s", turn=1)
    notes = [heap.note(f"note {index}", scope="note", turn=1) for index in range(7)]
    notice = heap_notice(archived, notes)
    assert notice is not None and notice.startswith(HEAP_NOTICE_MARK)
    assert "2 dropped message(s)" in notice and "compaction #1 (h1–h2)" in notice
    assert "note 6" in notice and "note 1" not in notice
    assert heap_notice([], []) is None


class ScriptedRegistry:
    def __init__(self) -> None:
        self.calls: list[list[Message]] = []

    async def stream(self, model_id: str, messages: list[Message], tools: list[dict[str, Any]]):
        del model_id, tools
        self.calls.append(list(messages))
        if len(self.calls) == 1:
            yield StreamEvent(type="toolcall_start", content_index=0, tool_call_id="c9", tool_name="ping")
            yield StreamEvent(type="toolcall_delta", content_index=0, delta="{}")
        else:
            yield StreamEvent(type="text_delta", delta="done")
        yield StreamEvent(type="usage", prompt_tokens=90, completion_tokens=1, total_tokens=91)
        yield StreamEvent(type="done")


def ping() -> str:
    return "pong"


def test_harness_archives_dropped_turns_and_annotates_summary() -> None:
    heap = ContextHeap()
    heap.note("remember: auth tokens live in redis", scope="note", turn=0)
    registry = ScriptedRegistry()
    harness = CoreHarness(
        registry=registry,  # type: ignore[arg-type]
        model_id="fake:test",
        system_prompt="system",
        config=HarnessConfig(max_turns=8, context_limits={"fake:test": 100}, context_compact_ratio=0.8,
                             compaction_keep_recent_tools=1),
        tools=[Tool(ping)],
        addons=[CompactionAddon(KeepSystemRecentCompactor(keep_recent_tools=1)), ContextHeapAddon(heap)],
    )
    prior = [Message(role="user", content=f"earlier task {index} about the parser") for index in range(6)]
    result = asyncio.run(harness.run("go", conversation=prior))

    assert result.output_text == "done"
    assert harness.state.heap is heap and harness.state.heap_scope == harness.agent_id
    archived = [entry for entry in heap.entries if entry.kind == "message"]
    assert archived and {entry.scope for entry in archived} == {harness.agent_id}
    assert any(entry.kind == "summary" for entry in heap.entries)
    assert heap.search("parser")
    sent = "\n".join(str(message.content) for message in registry.calls[-1])
    assert HEAP_NOTICE_MARK in sent and "auth tokens live in redis" in sent
    completed = [event for event in harness.sink.events if event.event_type == "compaction_completed"]
    assert completed and sum(event.payload["heap_entries"] for event in completed) == len(heap.entries) - 1


def test_heap_addon_shares_heap_with_children() -> None:
    addon = ContextHeapAddon()
    child = addon.fork_for_child(None)
    assert child.heap is addon.heap
