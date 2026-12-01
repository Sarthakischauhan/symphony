"""The live transcript follows its tail, respects a scrolled-up reader, and
updates rows in place instead of remounting them."""

from __future__ import annotations

import asyncio
import re
from pathlib import Path

import pytest
from textual import events
from textual.pilot import Pilot
from textual.widget import Widget
from textual.widgets import Static

from coding_agent.tui.app import CodingAgentApp
from coding_agent.tui.composer.input import QueuedTurn
from coding_agent.tui.tools.calls import BashToolWidget, GenerateImageWidget, PatchDiffWidget
from coding_agent.tui.tools.snapshots import CompletedRunSummary, ToolCallSummary
from coding_agent.tui.tools.modal import ToolCallModal
from coding_agent.tui.tools.calls import LIVE_OUTPUT_TAIL_LINES
from coding_agent.tui.transcript.messages import AssistantMessage, UserMessage
from coding_agent.tui.transcript.scroll import TranscriptScroll

SIZE = (100, 30)


def _app(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> CodingAgentApp:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    return CodingAgentApp(workspace=tmp_path)


def test_completed_run_releases_folded_tool_widgets(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    app = _app(monkeypatch, tmp_path)

    async def run() -> None:
        async with app.run_test(size=SIZE) as pilot:
            app.set_thinking("Working")
            _read(app, "read")
            old_group = app._tool_groups["read"]
            app.add_tool("bash", "bash")
            app.update_tool("bash", arguments={"command": "echo ok"}, status="running")
            app.update_tool("bash", status="done", result="ok")
            app.set_assistant("Done", new=True)
            app.finish_assistant()
            await pilot.pause()
            card = app._tools["bash"]
            assert card.is_attached
            app.finish_process("done")
            await pilot.pause()
            assert not card.is_attached
            assert "bash" not in app._tools
            summary = app.query_one(CompletedRunSummary)
            assert "bash" in summary.call_ids
            assert app._tool_groups["read"] is summary
            assert old_group is not summary and not old_group.is_attached
            app.update_tool("bash", status="done", result="duplicate")
            assert "bash" not in app._tools
            assert summary.call_ids.count("bash") == 1

    asyncio.run(run())


def _read(app: CodingAgentApp, call_id: str, status: str = "done") -> None:
    app.add_tool(call_id, "read_file")
    app.update_tool(call_id, arguments={"path": f"src/{call_id}.py"}, status="running")
    if status != "running":
        app.update_tool(call_id, status=status, result="ok")


def _stream_step(app: CodingAgentApp, step: int) -> None:
    """One streamed update; a cycle of thinking, tool rows and assistant text."""
    phase = step % 10
    if phase < 3:
        app.set_reasoning(f"Weighing option {step}. " * (phase + 1), new=phase == 0)
    elif phase == 3:
        app.finish_reasoning()
        _read(app, f"read-{step}", status="running")
    elif phase < 7:
        app.update_tool(f"read-{step - phase + 3}", status="done", result="ok")
        _read(app, f"read-{step}")
    else:
        app.set_assistant(f"Progress note {step}. " * (phase - 5), new=phase == 7)
        if phase == 9:
            app.finish_assistant()


async def _overflowing_run(app: CodingAgentApp, pilot: Pilot[None]) -> TranscriptScroll:
    transcript = app.query_one("#transcript", TranscriptScroll)
    app.mount_transcript(UserMessage("trace the render loop"))
    for step in range(40):
        _stream_step(app, step)
    await pilot.pause()
    assert transcript.max_scroll_y > 10
    return transcript


def _timeline(app: CodingAgentApp) -> list[Widget]:
    assert app._process is not None
    return list(app._process.children)


@pytest.mark.slow
def test_follow_stays_at_the_bottom_over_100_streamed_updates(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    app = _app(monkeypatch, tmp_path)

    async def _run() -> None:
        async with app.run_test(size=SIZE) as pilot:
            await pilot.pause()
            transcript = app.query_one("#transcript", TranscriptScroll)
            app.mount_transcript(UserMessage("trace the render loop"))
            missed = []
            for step in range(100):
                _stream_step(app, step)
                await pilot.pause()
                if transcript.scroll_offset.y != transcript.max_scroll_y:
                    missed.append(step)
            assert missed == []
            assert transcript.max_scroll_y > 0
            assert transcript.scroll_y == transcript.max_scroll_y

    asyncio.run(_run())


@pytest.mark.slow
def test_scrolled_up_reader_stays_put_while_rows_append_and_groups_fold(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    app = _app(monkeypatch, tmp_path)

    async def _run() -> None:
        async with app.run_test(size=SIZE) as pilot:
            await pilot.pause()
            transcript = await _overflowing_run(app, pilot)
            transcript.scroll_to(y=5, animate=False)
            await pilot.pause()
            assert transcript.scroll_y == 5

            for index in range(6):
                _read(app, f"late-{index}")
                await pilot.pause()
                assert transcript.scroll_y == 5
            group = list(app.query(ToolCallSummary))[-1]
            assert not group.is_expanded
            app.set_assistant("The late reads are done.", new=True)
            await pilot.pause()
            assert not group.is_expanded
            assert transcript.scroll_y == 5

            # Back at the end, the anchor re-engages and follows again.
            transcript.scroll_end(animate=False)
            await pilot.pause()
            for index in range(6):
                _read(app, f"tail-{index}")
                await pilot.pause()
                assert transcript.scroll_y == transcript.max_scroll_y

    asyncio.run(_run())


def test_wheel_over_a_live_thought_scrolls_the_transcript(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    app = _app(monkeypatch, tmp_path)

    async def _run() -> None:
        async with app.run_test(size=SIZE) as pilot:
            await pilot.pause()
            transcript = await _overflowing_run(app, pilot)
            thought_text = "Weighing the next file. " * 200
            app.set_reasoning(thought_text, new=True)
            await pilot.pause()
            assert app._reasoning is not None
            inner = app._reasoning._scroll
            assert inner.max_scroll_y > 0
            assert transcript.scroll_y == transcript.max_scroll_y
            start = transcript.scroll_y

            ticks = 3
            for _ in range(ticks):
                # Pilot has no wheel helper; this is how its clicks are posted.
                await pilot._post_mouse_events([events.MouseScrollUp], inner)
                thought_text += "Still weighing. " * 20
                app.set_reasoning(thought_text)
                await pilot.pause()

            # Every tick reached the transcript, once each, and the live
            # thought kept following its own newest text.
            assert transcript.scroll_y == start - ticks * app.scroll_sensitivity_y
            assert inner.scroll_y == inner.max_scroll_y

    asyncio.run(_run())


def test_run_end_collects_groups_and_keeps_final_text(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    app = _app(monkeypatch, tmp_path)

    async def _run() -> None:
        async with app.run_test(size=SIZE) as pilot:
            await pilot.pause()
            app.mount_transcript(UserMessage("fix the scroll"))
            for index in range(3):
                _read(app, f"a-{index}")
            app.set_assistant("Found the follow logic.", new=True)
            app.finish_assistant()
            await pilot.pause()
            opened = app.query_one(ToolCallSummary)
            assert not opened.is_expanded
            await pilot.click(opened)
            assert opened.is_expanded

            for index in range(2):
                _read(app, f"b-{index}")
            app.set_assistant("Anchored the transcript instead.", new=True)
            app.finish_assistant()
            await pilot.pause()
            app.finish_process("12s · 3 model calls · 5 tool calls")
            await pilot.pause()

            summary = app.query_one(CompletedRunSummary)
            assert [message.message_text for message in app.query(AssistantMessage)] == [
                "Anchored the transcript instead.",
            ]
            assert list(app.query(ToolCallSummary)) == [summary]
            assert summary.call_ids == ["a-0", "a-1", "a-2", "b-0", "b-1"]
            assert not summary.is_expanded
            await pilot.click(summary)
            await pilot.pause()
            assert summary.is_expanded

    asyncio.run(_run())


def test_running_to_done_changes_text_without_remounting(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    app = _app(monkeypatch, tmp_path)

    async def _run() -> None:
        async with app.run_test(size=SIZE) as pilot:
            await pilot.pause()
            app.mount_transcript(UserMessage("draw and inspect"))
            _read(app, "read-1", status="running")
            app.add_tool("image-1", "generate_image")
            app.update_tool("image-1", arguments={"prompt": "a lighthouse"}, status="running")
            await pilot.pause()
            group = app.query_one(ToolCallSummary)
            card = app.query_one(GenerateImageWidget)
            before = _timeline(app)
            running_text = group.render().plain

            app.update_tool("read-1", status="done", result="ok")
            app.update_tool("image-1", status="done", result="saved lighthouse.png")
            await pilot.pause()

            assert _timeline(app) == before
            assert app.query_one(ToolCallSummary) is group
            assert app.query_one(GenerateImageWidget) is card
            assert group.calls[0].status == "done"
            assert card.status == "done"
            # Only the tense changes once nothing in the run is still going.
            assert (running_text, group.render().plain) == ("Reading 1 file", "Read 1 file")

    asyncio.run(_run())


def test_a_new_turn_starts_fresh_tool_groups(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    app = _app(monkeypatch, tmp_path)
    monkeypatch.setattr(app, "run_agent", lambda content: None)

    async def _run() -> None:
        async with app.run_test(size=SIZE) as pilot:
            await pilot.pause()
            app._start_turn(QueuedTurn("first", "first", (), ()))
            _read(app, "call-0")
            app.finish_process("done")
            await pilot.pause()
            first = app.query_one(ToolCallSummary)

            # Providers may reuse call ids across runs; the new turn gets its own row.
            app._start_turn(QueuedTurn("second", "second", (), ()))
            _read(app, "call-0", status="running")
            await pilot.pause()
            groups = list(app.query(ToolCallSummary))
            assert groups[0] is first
            assert [call.status for call in first.calls] == ["done"]
            assert len(groups) == 2
            assert groups[1].parent is app._process
            assert [call.status for call in groups[1].calls] == ["running"]

    asyncio.run(_run())


def _bash_output(app: CodingAgentApp, call_id: str, line: int) -> None:
    assert app._presenter is not None
    app._presenter.handle(
        "tool_execution_output", {"tool_call_id": call_id, "delta": f"collected {line} items\n"}
    )


def _start_bash(app: CodingAgentApp, call_id: str) -> None:
    assert app._presenter is not None
    call = {"tool_call_id": call_id, "tool_name": "bash"}
    app._presenter.handle("tool_call_started", call)
    app._presenter.handle(
        "tool_execution_started", {**call, "arguments": {"command": "pytest -q"}}
    )


@pytest.mark.slow
def test_bash_card_identity_is_stable_across_output_and_status(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    app = _app(monkeypatch, tmp_path)

    async def _run() -> None:
        async with app.run_test(size=SIZE) as pilot:
            await pilot.pause()
            app.mount_transcript(UserMessage("run the tests"))
            _start_bash(app, "bash-1")
            await pilot.pause()
            card = app.query_one(BashToolWidget)
            tail = card.query_one(".bash-tool-tail", Static)
            before = _timeline(app)

            for line in range(20):
                _bash_output(app, "bash-1", line)
                await pilot.pause(0.1)  # Wait for the coalesced output tick.
                assert app.query_one(BashToolWidget) is card
                assert card.query_one(".bash-tool-tail", Static) is tail
                # A fixed window from the first chunk, so chunks never change its height.
                assert tail.region.height == LIVE_OUTPUT_TAIL_LINES
            assert tail.display
            shown = str(tail.render()).splitlines()
            assert shown == [f"collected {line} items" for line in range(20 - LIVE_OUTPUT_TAIL_LINES, 20)]
            assert tail.region.height == LIVE_OUTPUT_TAIL_LINES

            assert app._presenter is not None
            app._presenter.handle(
                "tool_execution_completed",
                {"tool_call_id": "bash-1", "tool_name": "bash", "result": "20 passed", "status": "success"},
            )
            await pilot.pause()
            assert _timeline(app) == before
            assert app.query_one(BashToolWidget) is card
            assert card.status == "done"
            assert not tail.display
            assert "Bash pytest -q" in str(card.query_one(".bash-tool-label").render())

            app._presenter.handle("run_completed", {"output_text": "20 tests passed."})
            await pilot.pause()
            assert not list(app.query(BashToolWidget))
            summary = app.query_one(CompletedRunSummary)
            assert summary.call_ids == ["bash-1"]

    asyncio.run(_run())


def test_long_bash_output_lines_are_clipped_to_one_row_each(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    app = _app(monkeypatch, tmp_path)

    async def _run() -> None:
        async with app.run_test(size=SIZE) as pilot:
            await pilot.pause()
            _start_bash(app, "bash-1")
            assert app._presenter is not None
            lines = [f"line {index} " + "x" * 300 for index in range(LIVE_OUTPUT_TAIL_LINES)]
            app._presenter.handle(
                "tool_execution_output", {"tool_call_id": "bash-1", "delta": "\n".join(lines) + "\n"}
            )
            await pilot.pause(0.1)  # Wait for the coalesced output tick.
            await pilot.pause()
            screen = app.export_screenshot().replace("&#160;", " ")
            # Each output line keeps one row, clipped with an ellipsis instead of wrapping.
            shown = re.findall(r"line (\d) x+…", screen)
            assert shown == [str(index) for index in range(LIVE_OUTPUT_TAIL_LINES)]

    asyncio.run(_run())


@pytest.mark.slow
def test_follow_stays_at_the_bottom_while_bash_output_streams(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    app = _app(monkeypatch, tmp_path)

    async def _run() -> None:
        async with app.run_test(size=SIZE) as pilot:
            await pilot.pause()
            transcript = await _overflowing_run(app, pilot)
            _start_bash(app, "bash-1")
            await pilot.pause()
            missed = []
            for line in range(60):
                _bash_output(app, "bash-1", line)
                await pilot.pause()
                if transcript.scroll_offset.y != transcript.max_scroll_y:
                    missed.append(line)
            assert missed == []
            card = app.query_one(BashToolWidget)
            assert card.region.bottom <= transcript.region.bottom

    asyncio.run(_run())


def test_patch_diff_card_updates_in_place(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    app = _app(monkeypatch, tmp_path)
    arguments = {"path": "src/app.py", "old_str": "old\n", "new_str": "new\nnewer\n"}

    async def _run() -> None:
        async with app.run_test(size=SIZE) as pilot:
            await pilot.pause()
            assert app._presenter is not None
            handle = app._presenter.handle
            call = {"tool_call_id": "patch-1", "tool_name": "patch"}
            handle("tool_call_started", call)
            handle("tool_call_delta", {**call, "delta": '{"path":"src/app.py"'})
            app._presenter.flush_stream_paints()
            await pilot.pause()
            card = app.query_one(PatchDiffWidget)
            label = card.query_one(".tool-call-label", Static)
            before = _timeline(app)
            assert str(label.render()).startswith("Update app.py")

            await pilot.click(card.query_one(".tool-call-header"))
            await pilot.pause()
            # A live patch stays in the transcript. Its card opens after it finishes.
            assert card.collapsed
            assert not isinstance(app.screen, ToolCallModal)

            handle("tool_execution_started", {**call, "arguments": arguments})
            await pilot.pause()
            assert "+2 -1" in str(label.render())
            handle("tool_execution_completed", {**call, "result": "patched src/app.py", "status": "success"})
            await pilot.pause()

            assert _timeline(app) == before
            assert app.query_one(PatchDiffWidget) is card
            assert card.query_one(".tool-call-label", Static) is label
            assert card.status == "done"
            assert card.collapsed
            await pilot.click(card.query_one(".tool-call-header"), times=2)
            await pilot.pause()
            assert isinstance(app.screen, ToolCallModal)
            await pilot.press("escape")
            await pilot.pause()

            handle("run_completed", {"output_text": "Updated the file."})
            await pilot.pause()
            assert not list(app.query(PatchDiffWidget))
            summary = app.query_one(CompletedRunSummary)
            assert summary.call_ids == ["patch-1"]

            # A tool result can arrive after the run has already folded.
            app.update_tool("patch-late", tool_name="patch", status="done", result="patched labels.py")
            await pilot.pause()
            assert list(app.query(ToolCallSummary)) == [summary]
            assert summary.call_ids == ["patch-1", "patch-late"]

    asyncio.run(_run())


def test_finished_group_rows_release_their_call_models(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    app = _app(monkeypatch, tmp_path)

    async def _run() -> None:
        async with app.run_test(size=SIZE) as pilot:
            await pilot.pause()
            _read(app, "read-1")
            _read(app, "read-2", status="running")
            await pilot.pause()
            group = app.query_one(ToolCallSummary)
            assert "read-1" not in app._tools
            assert "read-2" in app._tools

            # A late duplicate event for a finished row changes nothing.
            app.update_tool("read-1", tool_name="read_file", status="preparing")
            await pilot.pause()
            assert list(app.query(ToolCallSummary)) == [group]
            assert [call.status for call in group.calls] == ["done", "running"]
            assert "read-1" not in app._tools

    asyncio.run(_run())
