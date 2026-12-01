"""A long transcript mounts only the rows near the viewport.

Rows away from it wait unmounted in ``ParkedRows`` spacers that keep their
place in the scroll range; scrolling mounts the rows it reaches.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from textual.pilot import Pilot
from textual.widget import Widget

from coding_agent.tui.app import CodingAgentApp
from coding_agent.tui.transcript import AssistantMessage, UserMessage
from coding_agent.tui.transcript import TranscriptScroll
from coding_agent.tui.welcome import Welcome
from coding_agent.tui.transcript import DeferredMarkdown
from coding_agent.tui.transcript import PARK_DELAY_S, ROW_GAP, ParkedRows, estimated_height

SIZE = (110, 40)
ROWS = 300


def _app(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> CodingAgentApp:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    return CodingAgentApp(workspace=tmp_path)


def _history(count: int) -> list[Widget]:
    rows: list[Widget] = []
    for index in range(count // 2):
        rows.append(UserMessage(f"Question {index}: what does module_{index}.py do?"))
        rows.append(AssistantMessage(f"**Answer {index}.** " + "It parses and writes files. " * 6))
    return rows


def _append(app: CodingAgentApp, count: int) -> list[Widget]:
    """Append rows the way a live session does; return them in order."""
    rows: list[Widget] = []
    with app.batch_update():
        for index in range(count // 2):
            user = UserMessage(f"Question {index}: what does module_{index}.py do?")
            app._mount_transcript(user)
            app.set_assistant(f"**Answer {index}.** " + "It parses and writes files. " * 6, new=True)
            app.finish_assistant()
            assert app._assistant is not None
            rows += [user, app._assistant]
    return rows


def _ordered(transcript: TranscriptScroll) -> list[Widget]:
    """Every message row, mounted or parked, in transcript order."""
    rows: list[Widget] = []
    for child in transcript.children:
        rows.extend(child.rows if isinstance(child, ParkedRows) else [child])
    return [row for row in rows if isinstance(row, (UserMessage, AssistantMessage))]


async def _settle(pilot: Pilot[None]) -> None:
    """Let rows mount, then let the rows far from the viewport park."""
    for _ in range(3):
        await pilot.pause()
    await pilot.pause(PARK_DELAY_S * 2)
    for _ in range(3):
        await pilot.pause()


def _shown(row: Widget) -> bool:
    return row.parent is not None


def _rows(transcript: TranscriptScroll) -> tuple[list[Widget], list[Widget]]:
    """Mounted message rows, and the message rows every spacer holds, in order.

    Without a provider the app also adds an offline notice; it is not counted.
    """
    mounted: list[Widget] = []
    parked: list[Widget] = []
    for child in transcript.children:
        if isinstance(child, ParkedRows):
            parked.extend(row for row in child.rows if isinstance(row, (UserMessage, AssistantMessage)))
        elif isinstance(child, (UserMessage, AssistantMessage)):
            mounted.append(child)
    return mounted, parked


def _in_view(transcript: TranscriptScroll, row: Widget) -> bool:
    region = row.virtual_region
    return region.bottom > transcript.scroll_y and region.y < transcript.scroll_y + transcript.size.height


def test_a_long_transcript_mounts_only_the_rows_near_its_end(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    app = _app(monkeypatch, tmp_path)

    async def run() -> None:
        async with app.run_test(size=SIZE) as pilot:
            rows = _append(app, ROWS)
            first, last = rows[0], rows[-1]
            await _settle(pilot)
            transcript = app.query_one("#transcript", TranscriptScroll)
            mounted, parked = _rows(transcript)
            assert _ordered(transcript) == rows
            assert len(mounted) < ROWS // 5
            assert _shown(last) and _in_view(transcript, last)
            assert not _shown(first)

    asyncio.run(run())


def test_scrolling_mounts_the_rows_it_reaches_and_parks_the_far_ones(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    app = _app(monkeypatch, tmp_path)

    async def run() -> None:
        async with app.run_test(size=SIZE) as pilot:
            rows = _append(app, ROWS)
            first, last = rows[0], rows[-1]
            await _settle(pilot)
            transcript = app.query_one("#transcript", TranscriptScroll)
            transcript.scroll_home(animate=False)
            await _settle(pilot)
            assert _shown(first) and _in_view(transcript, first)
            assert not _shown(last)
            mounted, parked = _rows(transcript)
            assert _ordered(transcript) == rows
            assert len(mounted) < ROWS // 5

            transcript.scroll_end(animate=False)
            await _settle(pilot)
            assert _shown(last) and _in_view(transcript, last)
            assert not _shown(first)
            assert _ordered(transcript) == rows

    asyncio.run(run())


def test_resumed_history_mounts_only_its_newest_rows(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    app = _app(monkeypatch, tmp_path)
    rows = _history(ROWS)

    async def run() -> None:
        async with app.run_test(size=SIZE) as pilot:
            app.mount_transcript_batch(rows[-10:])
            app.prepend_transcript_batch(rows[:-10])
            await _settle(pilot)
            transcript = app.query_one("#transcript", TranscriptScroll)
            mounted, parked = _rows(transcript)
            assert len(mounted) < ROWS // 5
            assert _ordered(transcript) == rows
            assert _shown(rows[-1]) and not _shown(rows[0])

    asyncio.run(run())


def test_rows_never_shown_never_parse_their_markdown(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    app = _app(monkeypatch, tmp_path)
    rows = _history(ROWS)

    async def run() -> None:
        async with app.run_test(size=SIZE) as pilot:
            app.mount_transcript_batch(rows)
            await _settle(pilot)
            oldest, newest = rows[1], rows[-1]
            assert isinstance(oldest, AssistantMessage) and isinstance(newest, AssistantMessage)
            assert isinstance(oldest._markdown, DeferredMarkdown) and isinstance(newest._markdown, DeferredMarkdown)
            assert oldest._markdown._built is None
            assert newest._markdown._built is not None

    asyncio.run(run())


def test_the_welcome_leaves_with_the_first_row_and_returns_on_clear(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    app = _app(monkeypatch, tmp_path)

    async def run() -> None:
        async with app.run_test(size=SIZE) as pilot:
            transcript = app.query_one("#transcript", TranscriptScroll)
            assert isinstance(transcript.welcome, Welcome)
            app._mount_transcript(UserMessage("hello"))
            await _settle(pilot)
            assert transcript.welcome is None
            assert not app.query(Welcome)
            app.action_clear_transcript()
            await _settle(pilot)
            assert isinstance(transcript.welcome, Welcome)
            assert list(app.query(Welcome)) == [transcript.welcome]
            assert not app.query(UserMessage)

    asyncio.run(run())


def test_resume_does_not_show_welcome_before_history_loads(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    # Hold startup at the first paint, before the agent or history can load.
    monkeypatch.setattr(CodingAgentApp, "_start_agent", lambda self: None)
    app = CodingAgentApp(workspace=tmp_path, session_id="saved")

    async def run() -> None:
        async with app.run_test(size=SIZE) as pilot:
            transcript = app.query_one("#transcript", TranscriptScroll)
            assert transcript.welcome is None
            assert not app.query(Welcome)
            app._mount_transcript(UserMessage("old conversation"))
            await pilot.pause()
            app.action_clear_transcript(show_welcome=False)
            await pilot.pause()
            assert transcript.welcome is None
            assert not app.query(Welcome)
            app._mount_transcript(UserMessage("resumed conversation"))
            await pilot.pause()
            assert len(app.query(UserMessage)) == 1

    asyncio.run(run())


def test_estimated_height_wraps_text_to_the_width() -> None:
    row = UserMessage("x" * 100)
    wide, narrow = estimated_height(row, 203), estimated_height(row, 53)
    assert wide == 1 + ROW_GAP
    assert narrow == 2 + ROW_GAP


def test_a_late_update_shows_a_parked_restored_card_in_its_place(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Resume registers older tool cards; one that finishes while parked mounts where it belongs."""
    from coding_agent.tui.tool_views import make_tool_widget

    app = _app(monkeypatch, tmp_path)

    async def run() -> None:
        async with app.run_test(size=SIZE) as pilot:
            card = make_tool_widget("bg-1", "bash", workspace=tmp_path)
            card.set_arguments({"command": "sleep 100", "background": True}, "")
            history = [UserMessage("start a job"), card, *_history(ROWS)]
            app._tools["bg-1"] = card
            app.prepend_transcript_batch(history)
            await _settle(pilot)
            transcript = app.query_one("#transcript", TranscriptScroll)
            assert card.parent is None
            app.update_tool("bg-1", tool_name="bash", status="done", result="finished")
            await _settle(pilot)
            assert card.parent is transcript
            assert not any(isinstance(child, ParkedRows) and card in child.rows for child in transcript.children)
            ordered = [child for child in transcript.children if not isinstance(child, ParkedRows)]
            assert ordered.index(card) < ordered.index(history[-1])
            transcript.scroll_home(animate=False)
            await _settle(pilot)
            assert _shown(history[0])

    asyncio.run(run())


def test_a_selected_row_stays_mounted_when_scrolled_far_away(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Textual drops unmounted widgets from a selection, so selected rows never park."""
    from textual.selection import Selection

    app = _app(monkeypatch, tmp_path)

    async def run() -> None:
        async with app.run_test(size=SIZE) as pilot:
            rows = _append(app, ROWS)
            await _settle(pilot)
            transcript = app.query_one("#transcript", TranscriptScroll)
            transcript.scroll_home(animate=False)
            await _settle(pilot)
            app.screen.selections = {rows[0]: Selection(None, None)}
            await pilot.pause()
            selected = app.screen.get_selected_text()
            assert selected and "Question 0" in selected
            transcript.scroll_end(animate=False)
            await _settle(pilot)
            assert _shown(rows[0]) and not _shown(rows[2])
            assert app.screen.get_selected_text() == selected

    asyncio.run(run())
