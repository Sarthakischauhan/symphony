
import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from coding_agent.tui.app import CodingAgentApp
from coding_agent.tui.history import _history_widgets as _history_rows
from coding_agent.tui.history import load_session_history
from coding_agent.tui.subagents import SubagentWidget
from coding_agent.tui.transcript import AssistantMessage, LazyRow, TranscriptScroll, UserMessage
from coding_agent.tui.widgets.bash import BashToolWidget
from coding_agent.tui.widgets.call import CompletedRunSummary
from core_ai.types import Message
from fake_inbox import FakeInbox


def _history_widgets(messages, events):  # type: ignore[no-untyped-def]
    return [row.build() if isinstance(row, LazyRow) else row for row in _history_rows(messages, events)]


def _fixture():
    calls = [
        {
            "id": "spawn",
            "function": {"name": "spawn_agent", "arguments": json.dumps({"prompt": "Inspect", "label": "Inspector"})},
        },
        {
            "id": "bash",
            "function": {"name": "bash", "arguments": json.dumps({"command": "pytest", "background": True})},
        },
    ]
    messages = [
        Message(role="user", content="Parent task"),
        Message(role="assistant", content="Starting work", tool_calls=calls),
        Message(role="tool", tool_call_id="spawn", content='{"child_id":"child"}'),
        Message(
            role="tool",
            tool_call_id="bash",
            content="started background job abc123\nlog: /tmp/abc123.log\nWait for completion",
        ),
        Message(role="user", content="Subagent Inspector (child) completed.\nChild-only output"),
        Message(
            role="user",
            content="Background job abc123 exit=0 after 1.0s. Last output:\nJob-only output\nFull log: /tmp/abc123.log",
        ),
        Message(role="assistant", content="Parent answer"),
    ]
    metadata = {
        "child_id": "child",
        "agent_id": "parent",
        "tool_call_id": "spawn",
        "child_session_id": "child-session",
        "label": "Inspector",
        "prompt": "Inspect",
        "status": "completed",
        "output_text": "Child-only output",
    }
    events = [
        ("agent_spawned", metadata),
        ("reasoning_completed", {"agent_id": "child", "parent_id": "parent", "text": "Child-only thought"}),
        (
            "tool_execution_completed",
            {
                "agent_id": "child",
                "parent_id": "parent",
                "tool_call_id": "child-tool",
                "tool_name": "read_file",
                "arguments": {"path": "child.py"},
            },
        ),
        ("tool_execution_completed", {"tool_call_id": "spawn", "collected": True}),
    ]
    return messages, events, metadata


@pytest.mark.parametrize("collected", [False, True])
def test_history_async_results_stay_in_cards(collected):
    messages, events, _ = _fixture()
    if not collected:
        events = [(kind, payload) for kind, payload in events if not payload.get("collected")]
    widgets = _history_widgets(messages, events)
    assert [widget.message_text for widget in widgets if isinstance(widget, UserMessage)] == ["Parent task"]
    assert [widget.message_text for widget in widgets if isinstance(widget, AssistantMessage)] == (
        ["Parent answer"] if collected else ["Starting work", "Parent answer"]
    )
    assert len([widget for widget in widgets if isinstance(widget, SubagentWidget)]) == 1
    bash = next(widget for widget in widgets if isinstance(widget, BashToolWidget))
    assert bash.call_id == "bash"
    assert "Job-only output" in bash.result
    assert not any(isinstance(widget, CompletedRunSummary) and "child-tool" in widget.call_ids for widget in widgets)


def test_completed_foreground_cards_fold_but_open_work_stays_open():
    messages = [
        Message(role="user", content="Finished task"),
        Message(role="assistant", content="", tool_calls=[
            {"id": "bash", "function": {"name": "bash", "arguments": json.dumps({"command": "pytest"})}},
            {"id": "spawn", "function": {"name": "spawn_agent", "arguments": json.dumps({"prompt": "Inspect"})}},
        ]),
        Message(role="tool", tool_call_id="bash", content="2 passed"),
        Message(role="tool", tool_call_id="spawn", content='{"child_id":"child"}'),
        Message(role="assistant", content="Finished answer"),
        Message(role="user", content="Current task"),
        Message(role="assistant", content="", tool_calls=[
            {"id": "bash-live", "function": {"name": "bash", "arguments": json.dumps({"command": "sleep 5"})}},
            {"id": "spawn-live", "function": {"name": "spawn_agent", "arguments": json.dumps({"prompt": "Continue"})}},
        ]),
        Message(role="tool", tool_call_id="bash-live", content=""),
        Message(role="tool", tool_call_id="spawn-live", content='{"child_id":"child-live"}'),
    ]
    events = [
        ("tool_execution_completed", {"run_id": "old", "tool_call_id": "bash", "collected": True}),
        ("agent_spawned", {"run_id": "old", "tool_call_id": "spawn", "child_id": "child", "collected": True}),
        ("tool_execution_completed", {"run_id": "new", "tool_call_id": "bash-live"}),
        ("agent_spawned", {"run_id": "new", "tool_call_id": "spawn-live", "child_id": "child-live"}),
    ]
    widgets = _history_widgets(messages, events)
    assert [widget.call_id for widget in widgets if isinstance(widget, SubagentWidget)] == ["spawn", "spawn-live"]
    assert not [widget for widget in widgets if isinstance(widget, BashToolWidget) and widget.call_id == "bash"]
    summary = next(widget for widget in widgets if isinstance(widget, CompletedRunSummary))
    assert "bash" in summary.call_ids
    assert [widget.call_id for widget in widgets if isinstance(widget, BashToolWidget)] == ["bash-live"]


def test_history_recognizes_legacy_child_result_without_events():
    messages, _, _ = _fixture()
    widgets = _history_widgets(messages, [])
    assert [widget.message_text for widget in widgets if isinstance(widget, UserMessage)] == ["Parent task"]


def test_history_preserves_real_user_messages_mentioning_jobs():
    messages = [
        Message(role="user", content="Background job unknown exit=0 after 1.0s. Last output:\ntext\nFull log: /tmp/log")
    ]
    widgets = _history_widgets(messages, [])
    assert len(widgets) == 1 and isinstance(widgets[0], UserMessage)


async def _unknown_child(child_id: str):
    from coding_agent.runtime.children import UnknownChild

    raise UnknownChild(child_id)


def test_resumed_child_card_opens_child_transcript(monkeypatch, tmp_path: Path):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    messages, events, metadata = _fixture()

    class Persistence:
        async def load_resume(self, *, session_id: str):
            messages = await self.load_conversation(session_id=session_id)
            return messages, messages

        async def load_conversation(self, **kwargs):
            return messages

        async def load_events(self, *, session_id):
            if session_id == "child-session":
                return [("run_completed", {"output_text": "Child-only output"})]
            return events

        async def load_children(self, **kwargs):
            return [metadata]

    app = CodingAgentApp(workspace=tmp_path)

    async def run():
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause()
            await app.workers.wait_for_complete()
            app._agent = SimpleNamespace(
                artifacts=None,
                persistence=(store := Persistence()),
                session_store=store,
                session_costs=lambda _session_id: {},
                session_id="parent-session",
                harness=SimpleNamespace(inbox=FakeInbox(), model_id="fake", child_tasks={}, state=SimpleNamespace(context_limit=lambda _: 10000)),
                child_thread=_unknown_child,
            )
            await app.query_one(TranscriptScroll).restore(await load_session_history(app._agent, app))
            await app.restore_subagents()
            await pilot.pause()
            card = app.query_one(SubagentWidget)
            assert card is app._tools["spawn"]
            assert card.record is app._subagents["child"]
            assert [widget.message_text for widget in app.query(UserMessage)] == ["Parent task"]
            assert card.open_screen()
            await pilot.pause()
            assert app.screen.child_id == "child"
            app.pop_screen()
            app._agent = None

    asyncio.run(run())


def test_live_background_card_survives_completion(monkeypatch, tmp_path: Path):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    app = CodingAgentApp(workspace=tmp_path)

    async def run():
        async with app.run_test(size=(100, 30)) as pilot:
            app.set_thinking("Working")
            app.add_tool("bash", "bash")
            app.update_tool("bash", arguments={"command": "pytest", "background": True}, status="running")
            app.update_tool("bash", status="done", result="started background job abc123")
            await pilot.pause()
            card = app.query_one(BashToolWidget)
            app.finish_process("Done")
            await pilot.pause()
            assert app.query_one(BashToolWidget) is card

    asyncio.run(run())


def test_history_ignores_orphan_event_calls_and_leftover_thoughts():
    messages = [
        Message(role="user", content="Check the daemon"),
        Message(
            role="assistant",
            content="",
            tool_calls=[
                {
                    "id": "call-1",
                    "function": {"name": "read_file", "arguments": json.dumps({"path": "main.rs"})},
                }
            ],
        ),
        Message(role="tool", tool_call_id="call-1", content="ok"),
        Message(role="assistant", content="Bottom line: daemon is separate."),
    ]
    events = [
        ("tool_execution_completed", {"run_id": "orphan-1", "tool_call_id": "ghost-1", "tool_name": "read_file", "collected": True}),
        ("tool_execution_completed", {"run_id": "orphan-2", "tool_call_id": "ghost-2", "tool_name": "read_file", "collected": True}),
        ("tool_execution_completed", {"run_id": "orphan-3", "tool_call_id": "ghost-3", "tool_name": "read_file", "collected": True}),
        ("tool_execution_completed", {"run_id": "orphan-4", "tool_call_id": "ghost-4", "tool_name": "read_file", "collected": True}),
        ("reasoning_completed", {"title": "Thought", "content": "Thought for assistant 1"}),
        ("reasoning_completed", {"title": "Thought", "content": "Thought for assistant 2"}),
        ("reasoning_completed", {"title": "Thought", "content": "Orphan thought from cancelled turn"}),
        ("tool_execution_completed", {"run_id": "real-run", "tool_call_id": "call-1", "collected": True}),
        ("run_completed", {"run_id": "real-run", "completion_verb": "Percolated", "duration": "8s"}),
    ]
    widgets = _history_widgets(messages, events)
    assert [type(widget).__name__ for widget in widgets] == [
        "UserMessage",
        "CompletedRunSummary",
        "AssistantMessage",
    ]
    summary = next(widget for widget in widgets if isinstance(widget, CompletedRunSummary))
    assert summary.render().plain == "Percolated for 8s"
    assert summary.call_ids == ["call-1"]


def test_history_matches_run_completion_metadata_by_run_id():
    messages = [
        Message(role="user", content="Quick question"),
        Message(role="assistant", content="Short answer"),
        Message(role="user", content="Inspect file"),
        Message(
            role="assistant",
            content="",
            tool_calls=[
                {
                    "id": "call-2",
                    "function": {"name": "read_file", "arguments": json.dumps({"path": "app.py"})},
                }
            ],
        ),
        Message(role="tool", tool_call_id="call-2", content="ok"),
        Message(role="assistant", content="Inspected."),
    ]
    events = [
        ("run_completed", {"run_id": "run-1", "completion_verb": "Mused", "duration": "2s"}),
        ("tool_execution_completed", {"run_id": "run-2", "tool_call_id": "call-2", "collected": True}),
        ("run_completed", {"run_id": "run-2", "completion_verb": "Cooked", "duration": "14s"}),
        ("run_completed_meta", {"run_id": "run-2", "completion_verb": "Orbited", "duration": "15s"}),
    ]
    widgets = _history_widgets(messages, events)
    summaries = [widget for widget in widgets if isinstance(widget, CompletedRunSummary)]
    assert len(summaries) == 1
    assert summaries[0].render().plain == "Orbited for 15s"


def test_history_preserves_recorded_codemode_nested_calls_and_drops_orphan_codemode():
    messages = [
        Message(role="user", content="Scan files with codemode"),
        Message(
            role="assistant",
            content="",
            tool_calls=[
                {
                    "id": "cm-1",
                    "function": {"name": "codemode", "arguments": json.dumps({"code": "await tools.read_file(path='a.py')"})},
                }
            ],
        ),
        Message(role="tool", tool_call_id="cm-1", content="done"),
        Message(role="assistant", content="Scanned a.py and b.py."),
    ]
    events = [
        ("tool_execution_started", {"run_id": "orphan-run", "tool_call_id": "cm-orphan", "tool_name": "codemode", "collected": True}),
        ("tool_execution_started", {"run_id": "orphan-run", "tool_call_id": "orphan-nested", "tool_name": "read_file", "arguments": {"path": "ghost.py"}, "collected": True}),
        ("tool_execution_completed", {"run_id": "orphan-run", "tool_call_id": "orphan-nested", "tool_name": "read_file", "status": "success", "collected": True}),
        ("tool_execution_completed", {"run_id": "orphan-run", "tool_call_id": "cm-orphan", "tool_name": "codemode", "status": "success", "collected": True}),
        ("tool_execution_started", {"run_id": "real-run", "tool_call_id": "cm-1", "tool_name": "codemode", "collected": True}),
        ("tool_execution_started", {"run_id": "real-run", "tool_call_id": "nested-1", "tool_name": "read_file", "arguments": {"path": "a.py"}, "collected": True}),
        ("tool_execution_completed", {"run_id": "real-run", "tool_call_id": "nested-1", "tool_name": "read_file", "status": "success", "result": "ok", "collected": True}),
        ("tool_execution_started", {"run_id": "real-run", "tool_call_id": "nested-2", "tool_name": "read_file", "arguments": {"path": "b.py"}, "collected": True}),
        ("tool_execution_completed", {"run_id": "real-run", "tool_call_id": "nested-2", "tool_name": "read_file", "status": "success", "result": "ok", "collected": True}),
        ("tool_execution_completed", {"run_id": "real-run", "tool_call_id": "cm-1", "tool_name": "codemode", "status": "success", "collected": True}),
        ("run_completed", {"run_id": "real-run", "completion_verb": "Percolated", "duration": "6s"}),
    ]
    widgets = _history_widgets(messages, events)
    assert [type(widget).__name__ for widget in widgets] == [
        "UserMessage",
        "CompletedRunSummary",
        "AssistantMessage",
    ]
    summary = next(widget for widget in widgets if isinstance(widget, CompletedRunSummary))
    assert summary.render().plain == "Percolated for 6s"
    assert summary.call_ids == ["cm-1", "nested-1", "nested-2"]


