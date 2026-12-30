"""The v2 session store: messages.jsonl, events.jsonl and session.json per session."""

from __future__ import annotations

import asyncio
import base64
import json
import multiprocessing
import threading
import time
from pathlib import Path

import pytest
from coding_agent.addons.persistence.jsonl import JsonlPersistence, sessions_dir
from core_ai.types import Message, StreamEvent

from core_harness import (
    COMPACTED_CONTEXT_MARK,
    Checkpoint,
    ChildConfig,
    CoreHarness,
    HarnessConfig,
    PersistenceAddon,
    SubagentAddon,
)

PNG = base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"\x00" * 32).decode()


def run(coro):
    return asyncio.run(coro)


def lines(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def msgs(*pairs: tuple[str, str]) -> list[Message]:
    return [Message(role=role, content=content) for role, content in pairs]


def test_layout_and_round_trip(tmp_path: Path) -> None:
    store = JsonlPersistence(tmp_path)
    store.client = "tui"
    conversation = msgs(("system", "s"), ("user", "fix the bug"), ("assistant", "done"))
    run(store.save_conversation(session_id="a", messages=conversation))

    folder = tmp_path / "a"
    assert {path.name for path in folder.iterdir()} >= {"messages.jsonl", "session.json"}
    assert [record["seq"] for record in lines(folder / "messages.jsonl")] == [1, 2, 3]
    manifest = json.loads((folder / "session.json").read_text())
    assert manifest["version"] == 2 and manifest["client"] == "tui"
    assert manifest["title"] == "fix the bug" and manifest["message_count"] == 3
    assert run(JsonlPersistence(tmp_path).load_conversation(session_id="a")) == conversation


def test_saving_appends_only_new_messages(tmp_path: Path) -> None:
    store = JsonlPersistence(tmp_path)
    first = msgs(("system", "s"), ("user", "one"))
    run(store.save_conversation(session_id="a", messages=first))
    run(store.save_conversation(session_id="a", messages=first))
    run(store.save_conversation(session_id="a", messages=first + msgs(("assistant", "two"))))
    assert [r["message"]["content"] for r in lines(tmp_path / "a" / "messages.jsonl")] == ["s", "one", "two"]


def test_in_place_edit_is_not_a_compaction(tmp_path: Path) -> None:
    store = JsonlPersistence(tmp_path)
    run(store.save_conversation(session_id="a", messages=msgs(("system", "s"), ("user", "u"), ("tool", "big"))))
    edited = msgs(("system", "s"), ("user", "u"), ("tool", "[stub]"), ("assistant", "next"))
    run(store.save_conversation(session_id="a", messages=edited))
    records = lines(tmp_path / "a" / "messages.jsonl")
    assert not any("compaction" in record for record in records)
    assert [r["message"]["content"] for r in records][-1] == "next"


def test_compaction_keeps_history_and_resumes_from_the_boundary(tmp_path: Path) -> None:
    store = JsonlPersistence(tmp_path)
    long = msgs(("system", "s"), ("user", "task"), ("assistant", "a"), ("user", "b"), ("assistant", "c"))
    run(store.save_conversation(session_id="a", messages=long))
    compacted = msgs(("system", "s"), ("user", f"{COMPACTED_CONTEXT_MARK}\nsummary"), ("assistant", "c"))
    run(store.save_conversation(session_id="a", messages=compacted))
    run(store.save_conversation(session_id="a", messages=compacted))

    records = lines(tmp_path / "a" / "messages.jsonl")
    boundaries = [record for record in records if "compaction" in record]
    assert len(boundaries) == 1 and boundaries[0]["compaction"]["through_seq"] == 5
    assert run(store.load_conversation(session_id="a")) == compacted
    transcript = run(store.load_transcript(session_id="a"))
    assert [m.content for m in transcript][:5] == ["s", "task", "a", "b", "c"]
    assert len(run(store.load_compactions("a"))) == 1


def test_messages_that_outlive_a_compaction_are_written_once(tmp_path: Path) -> None:
    store = JsonlPersistence(tmp_path)
    long = msgs(("system", "s"), ("user", "task"), ("assistant", "a"), ("user", "keep me"), ("assistant", "c"))
    run(store.save_conversation(session_id="a", messages=long))
    mark = ("user", f"{COMPACTED_CONTEXT_MARK}\nsummary")
    compacted = msgs(("system", "s"), ("user", "task"), ("user", "keep me"), mark, ("assistant", "c"))[:4]
    run(store.save_conversation(session_id="a", messages=compacted))
    again = msgs(("system", "s"), ("user", "task"), ("user", "keep me"), mark, ("assistant", "new"))
    run(store.save_conversation(session_id="a", messages=again))

    assert run(JsonlPersistence(tmp_path).load_conversation(session_id="a")) == again
    transcript = [m.content for m in run(store.load_transcript(session_id="a"))]
    assert transcript.count("keep me") == 1 and transcript[-1] == "new"
    assert any(record.get("kept") == 4 for record in lines(tmp_path / "a" / "messages.jsonl"))


def test_events_skip_deltas_dedupe_and_collect_after_the_run(tmp_path: Path) -> None:
    store = JsonlPersistence(tmp_path)

    def emit(kind: str, seq: int, **extra) -> None:
        run(store.append_event(event_type=kind, payload={"session_id": "a", "run_id": "r", "seq": seq, **extra}))

    emit("run_started", 1)
    emit("text_delta", 2, delta="x")
    emit("tool_execution_started", 3)
    emit("tool_execution_started", 3)
    emit("run_completed", 4)

    events = run(store.load_events(session_id="a"))
    assert [kind for kind, _ in events] == ["run_started", "tool_execution_started", "run_completed"]
    assert events[1][1]["collected"] is True and "collected" not in events[0][1]
    assert run(store.collect_run_events(session_id="a", run_id="r")) == []


def test_usage_costs_and_children(tmp_path: Path) -> None:
    store = JsonlPersistence(tmp_path)
    for seq, cost in ((1, 0.25), (2, 0.5)):
        run(store.append_event(event_type="usage", payload={
            "session_id": "a", "run_id": "r", "seq": seq, "model_id": "m", "session_cost": cost}))
    run(store.append_event(event_type="agent_spawned", payload={
        "session_id": "a", "run_id": "r", "seq": 3, "child_id": "c1", "child_session_id": "c1", "label": "x"}))
    run(store.append_event(event_type="agent_completed", payload={
        "session_id": "a", "run_id": "r", "seq": 4, "child_id": "c1", "output_text": "ok"}))
    run(store.save_conversation(session_id="c1", messages=msgs(("user", "child task"))))

    assert store.session_costs("a") == {"m": 0.75}
    [child] = run(store.load_children(parent_session_id="a"))
    assert (child["label"], child["status"], child["output_text"]) == ("x", "completed", "ok")
    assert [row.session_id for row in run(store.list_sessions())] == ["a"]


def test_listing_reads_manifests_newest_first(tmp_path: Path) -> None:
    store = JsonlPersistence(tmp_path)
    run(store.save_conversation(session_id="old", messages=msgs(("user", "first"))))
    time.sleep(0.01)
    run(store.save_conversation(session_id="new", messages=msgs(("user", f"{COMPACTED_CONTEXT_MARK}"),
                                                                ("user", "second"))))
    (tmp_path / "v1-leftover").mkdir()
    (tmp_path / "v1-leftover" / "transcript.jsonl").write_text("{}\n")
    rows = run(store.list_sessions())
    assert [(row.session_id, row.first_message, row.message_count) for row in rows] == [
        ("new", "second", 2), ("old", "first", 1)]


def test_checkpoints_fork_points_and_fork(tmp_path: Path) -> None:
    store = JsonlPersistence(tmp_path)
    store.checkpoint_metadata = lambda: {"goal": "ship it"}
    store.remember_workspace("a", tmp_path / "project")
    conversation = msgs(("system", "s"), ("user", "u1"), ("assistant", "a1"))
    for turn, extra in enumerate((["u2", "a2"], [])):
        run(store.save_conversation(session_id="a", messages=conversation))
        run(store.save_checkpoint(checkpoint=Checkpoint(session_id="a", turn=turn, status="completed")))
        conversation = conversation + msgs(*[("user" if i % 2 == 0 else "assistant", t) for i, t in enumerate(extra)])
    run(store.save_checkpoint(checkpoint=Checkpoint(session_id="a", turn=2, status="running")))

    assert store.checkpoint_goal("a") == "ship it"
    assert run(store.load_checkpoint(session_id="a")).status == "running"
    assert run(store.list_fork_checkpoints("a")) == [{"checkpoint_id": 1, "message_count": 3},
                                                      {"checkpoint_id": 2, "message_count": 5}]
    new_id, selected = run(store.fork_session("a", 1))
    assert selected == 1
    assert [m.content for m in run(store.load_conversation(session_id=new_id))] == ["s", "u1", "a1"]
    forked = json.loads((tmp_path / new_id / "session.json").read_text())
    assert forked["workspace"] == str((tmp_path / "project").resolve())
    assert forked["forked_from"] == {"source_session_id": "a", "checkpoint_id": 1}
    assert forked["checkpoint"]["metadata"] == {"goal": "ship it"}
    with pytest.raises(ValueError):
        run(store.fork_session("a", 9))


def test_images_are_archived_once_and_hydrated(tmp_path: Path) -> None:
    store = JsonlPersistence(tmp_path)
    image = [{"type": "text", "text": "look"}, {"type": "image", "media_type": "image/png", "data": PNG}]
    run(store.save_conversation(session_id="a", messages=[Message(role="user", content=image)] * 2))
    blobs = list((tmp_path / "a" / "images").iterdir())
    assert len(blobs) == 1
    assert PNG not in (tmp_path / "a" / "messages.jsonl").read_text()
    loaded = run(store.load_conversation(session_id="a"))[0].content
    assert loaded[1]["data"] == PNG


def test_torn_line_and_another_writer(tmp_path: Path) -> None:
    store = JsonlPersistence(tmp_path)
    run(store.save_conversation(session_id="a", messages=msgs(("user", "one"))))
    with (tmp_path / "a" / "messages.jsonl").open("a") as handle:
        handle.write('{"seq": 2, "mess')
    other = JsonlPersistence(tmp_path)
    run(other.save_conversation(session_id="a", messages=msgs(("user", "one"), ("assistant", "two"))))
    assert [m.content for m in run(store.load_conversation(session_id="a"))] == ["one", "two"]


def test_unsafe_ids_symlinks_and_foreign_formats_are_refused(tmp_path: Path) -> None:
    store = JsonlPersistence(tmp_path)
    for bad in ("..", "a/b", "", "x y"):
        with pytest.raises(ValueError):
            store.session_dir(bad)
    (tmp_path / "linked").symlink_to(tmp_path)
    with pytest.raises(ValueError):
        run(store.save_conversation(session_id="linked", messages=msgs(("user", "x"))))
    (tmp_path / "newer").mkdir()
    (tmp_path / "newer" / "session.json").write_text(json.dumps({"version": 3}))
    with pytest.raises(ValueError, match="unsupported session format"):
        run(store.save_conversation(session_id="newer", messages=msgs(("user", "x"))))


def _hold_lock(root: str, ready, release) -> None:
    store = JsonlPersistence(root)
    with store._writing("a"):
        ready.set()
        release.wait(10)


def test_one_writer_per_session_across_processes(tmp_path: Path) -> None:
    context = multiprocessing.get_context("spawn")
    ready, release = context.Event(), context.Event()
    holder = context.Process(target=_hold_lock, args=(str(tmp_path), ready, release))
    holder.start()
    try:
        assert ready.wait(20)
        threading.Timer(0.3, release.set).start()
        started = time.monotonic()
        run(JsonlPersistence(tmp_path).save_conversation(session_id="a", messages=msgs(("user", "x"))))
        assert time.monotonic() - started >= 0.25
    finally:
        release.set()
        holder.join(10)


def test_disk_work_runs_off_the_event_loop_and_survives_cancellation(tmp_path: Path) -> None:
    store = JsonlPersistence(tmp_path)

    async def scenario() -> None:
        task = asyncio.create_task(store.save_conversation(session_id="a", messages=msgs(("user", "x"))))
        await asyncio.sleep(0)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    run(scenario())
    assert run(store.load_conversation(session_id="a")) == msgs(("user", "x"))


class EchoRegistry:

    def __init__(self) -> None:
        self.calls: list[list[Message]] = []

    async def stream(self, model_id, messages, tools, **_):
        self.calls.append(list(messages))
        yield StreamEvent(type="text_delta", content_index=0, delta="hello")
        yield StreamEvent(type="usage", prompt_tokens=5, completion_tokens=1, total_tokens=6)
        yield StreamEvent(type="done", content_index=0)


def test_harness_resumes_from_the_store(tmp_path: Path) -> None:
    registry = EchoRegistry()

    def harness() -> CoreHarness:
        return CoreHarness(registry=registry, model_id="fake:test", system_prompt="sys",  # type: ignore[arg-type]
                           config=HarnessConfig(), addons=[PersistenceAddon(JsonlPersistence(tmp_path))],
                           session_id="a")

    run(harness().run("one"))
    run(harness().run("two"))
    assert [(m.role, m.content) for m in registry.calls[1]] == [
        ("system", "sys"), ("user", "one"), ("assistant", "hello"), ("user", "two")]


def test_tui_and_shared_roots_are_separate(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SYMPHONY_HOME", str(tmp_path))
    assert sessions_dir(client="tui") == tmp_path / "tui" / "sessions" / "v2"
    assert sessions_dir() == tmp_path / "sessions" / "v2"


def test_child_sessions_share_store_and_restore_transcripts_by_id(tmp_path: Path) -> None:
    async def scenario() -> None:
        store = JsonlPersistence(tmp_path / "sessions")
        parent = CoreHarness(
            registry=EchoRegistry(), model_id="fake:test", system_prompt="parent",
            config=HarnessConfig(), session_id="parent-session", agent_id="parent",
            addons=[PersistenceAddon(store), SubagentAddon(background=True,
                configure=lambda **_: ChildConfig(addons=[PersistenceAddon(store)]))],
        )
        await parent.run("Parent task")
        response = await parent.tools["spawn_agent"].execute(
            sink=parent.sink, args={"prompt": "Child task"})
        child_id = json.loads(response)["child_id"]
        await parent.child_tasks[child_id].task
        restarted_store = JsonlPersistence(tmp_path / "sessions")
        children = await restarted_store.load_children(parent_session_id="parent-session")
        assert len(children) == 1
        assert children[0]["status"] == "completed"
        child_messages = await restarted_store.load_conversation(session_id=child_id)
        assert child_messages[-1].content == "hello"
        events = await restarted_store.load_events(session_id=child_id)
        assert events[0][0] == "run_started"
        assert any(event == "run_completed" for event, _ in events)
        assert all(payload["agent_id"] == child_id and payload["parent_id"] == "parent"
                   for _, payload in events)
        assert not any(event in {"text_delta", "reasoning_delta", "tool_call_delta"}
                       for event, _ in events)
        assert [session.session_id for session in await restarted_store.list_sessions()] == ["parent-session"]
        restarted = CoreHarness(
            registry=EchoRegistry(), model_id="fake:test", system_prompt="parent",
            config=HarnessConfig(), session_id="parent-session", agent_id="parent",
            addons=[PersistenceAddon(restarted_store), SubagentAddon(background=True)],
        )
        assert set(restarted.tools) == {"spawn_agent", "message_agent"}
        assert children[0]["output_text"] == "hello"

    asyncio.run(scenario())


def test_fork_of_a_finished_child_session_opens_as_a_listed_session(tmp_path: Path) -> None:

    async def scenario() -> None:
        store = JsonlPersistence(tmp_path)
        store.client = "tui"
        parent = CoreHarness(
            registry=EchoRegistry(), model_id="fake:test", system_prompt="parent", config=HarnessConfig(),
            session_id="parent-session", agent_id="parent",
            addons=[PersistenceAddon(store), SubagentAddon(
                background=True, configure=lambda **_: ChildConfig(addons=[PersistenceAddon(store)]))],
        )
        response = await parent.tools["spawn_agent"].execute(sink=parent.sink, args={"prompt": "Child task"})
        child = parent.child_tasks[json.loads(response)["child_id"]]
        await child.task
        assert [row.session_id for row in await store.list_sessions()] == ["parent-session"]
        new_id, checkpoint = await store.fork_session(child.session_id)
        assert checkpoint == 1
        assert new_id in [row.session_id for row in await store.list_sessions()]
        transcript = await JsonlPersistence(tmp_path).load_transcript(session_id=new_id)
        assert [m.content for m in transcript if m.role != "system"] == ["Child task", "hello"]
        assert json.loads((tmp_path / new_id / "session.json").read_text())["forked_from"] == {
            "source_session_id": child.session_id, "checkpoint_id": 1}

    asyncio.run(scenario())
