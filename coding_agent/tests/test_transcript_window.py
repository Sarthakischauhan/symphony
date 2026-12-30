
from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest
from coding_agent.tui.app import CodingAgentApp
from coding_agent.tui.transcript import (
    PAGE_ROWS,
    AssistantMessage,
    EarlierRows,
    LazyRow,
    Notice,
    Row,
    TranscriptScroll,
    TranscriptSkeleton,
    UserMessage,
)
from coding_agent.tui.welcome import Welcome
from fake_inbox import FakeInbox
from textual.pilot import Pilot
from textual.widget import Widget

SIZE = (110, 40)
ROWS = 300


def _app(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> CodingAgentApp:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    app = CodingAgentApp(workspace=tmp_path)
    monkeypatch.setattr(app, "_start_agent", lambda: None)
    return app


def _history(count: int) -> list[Widget]:
    rows: list[Widget] = []
    for index in range(count // 2):
        rows.append(UserMessage(f"Question {index}: what does module_{index}.py do?"))
        rows.append(AssistantMessage(f"**Answer {index}.** " + "It parses and writes files. " * 6))
    return rows


def _shown(transcript: TranscriptScroll) -> list[Widget]:
    return [child for child in transcript.children if isinstance(child, (UserMessage, AssistantMessage))]


def _ordered(transcript: TranscriptScroll) -> list[Widget]:
    rows = [*transcript.earlier, *_shown(transcript)]
    return [row for row in rows if isinstance(row, (UserMessage, AssistantMessage))]


def _restore(app: CodingAgentApp, rows: list[Row]) -> None:
    app.query_one("#transcript", TranscriptScroll).prepend_rows(rows)


async def _settle(pilot: Pilot[None]) -> None:
    for _ in range(4):
        await pilot.pause()


def test_resumed_history_mounts_only_its_newest_page(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    app = _app(monkeypatch, tmp_path)
    rows = _history(ROWS)

    async def run() -> None:
        async with app.run_test(size=SIZE) as pilot:
            _restore(app, rows)
            await _settle(pilot)
            transcript = app.query_one("#transcript", TranscriptScroll)
            assert _shown(transcript) == rows[-PAGE_ROWS:]
            assert _ordered(transcript) == rows
            header = transcript.children[0]
            assert isinstance(header, EarlierRows)
            assert f"{ROWS - PAGE_ROWS:,} earlier rows" in str(header.render())

    asyncio.run(run())


def test_waiting_rows_never_render(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    app = _app(monkeypatch, tmp_path)
    rows = _history(ROWS)

    async def run() -> None:
        async with app.run_test(size=SIZE) as pilot:
            _restore(app, rows)
            await _settle(pilot)
            oldest, newest = rows[1], rows[-1]
            assert isinstance(oldest, AssistantMessage) and isinstance(newest, AssistantMessage)
            assert oldest.parent is None and oldest._tail is None
            assert newest._tail is not None and newest._tail._cache is not None

    asyncio.run(run())


def test_scrolling_to_the_top_shows_a_page_and_keeps_the_reader_in_place(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    app = _app(monkeypatch, tmp_path)
    rows = _history(ROWS)

    async def run() -> None:
        async with app.run_test(size=SIZE) as pilot:
            _restore(app, rows)
            await _settle(pilot)
            transcript = app.query_one("#transcript", TranscriptScroll)
            transcript.release_anchor()
            reading = rows[-PAGE_ROWS]
            transcript.scroll_to(y=reading.virtual_region.y, animate=False, immediate=True)
            await _settle(pilot)
            assert _shown(transcript) == rows[-2 * PAGE_ROWS :]
            assert _ordered(transcript) == rows
            assert reading.virtual_region.y == transcript.scroll_y

    asyncio.run(run())


def test_clicking_the_header_shows_a_page(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    app = _app(monkeypatch, tmp_path)
    rows = _history(PAGE_ROWS + 4)

    async def run() -> None:
        async with app.run_test(size=SIZE) as pilot:
            _restore(app, rows)
            await _settle(pilot)
            transcript = app.query_one("#transcript", TranscriptScroll)
            transcript.scroll_home(animate=False, immediate=True)
            await _settle(pilot)
            assert _shown(transcript) == rows
            assert not transcript.query(EarlierRows)

            app.action_clear_transcript()
            _restore(app, rows)
            await _settle(pilot)
            header = transcript.query_one(EarlierRows)
            header.on_click(SimpleNamespace(stop=lambda: None))  # type: ignore[arg-type]
            await _settle(pilot)
            assert _shown(transcript) == rows
            assert header.parent is None

    asyncio.run(run())


def test_live_rows_all_stay_mounted(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    app = _app(monkeypatch, tmp_path)

    async def run() -> None:
        async with app.run_test(size=SIZE) as pilot:
            rows: list[Widget] = []
            for index in range(60):
                user = UserMessage(f"Question {index}")
                app._mount_transcript(user)
                app.set_assistant(f"Answer {index}", new=True)
                app.finish_assistant()
                rows += [user, app._assistant]
            await _settle(pilot)
            transcript = app.query_one("#transcript", TranscriptScroll)
            assert _shown(transcript) == rows
            assert not transcript.earlier

    asyncio.run(run())


def test_the_welcome_leaves_with_the_first_row_and_returns_on_clear(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    app = _app(monkeypatch, tmp_path)

    async def run() -> None:
        async with app.run_test(size=SIZE) as pilot:
            transcript = app.query_one("#transcript", TranscriptScroll)
            assert isinstance(transcript.placeholder, Welcome)
            app._mount_transcript(UserMessage("hello"))
            await _settle(pilot)
            assert transcript.placeholder is None
            assert not app.query(Welcome)
            app.action_clear_transcript()
            await _settle(pilot)
            assert isinstance(transcript.placeholder, Welcome)
            assert list(app.query(Welcome)) == [transcript.placeholder]
            assert not app.query(UserMessage)

    asyncio.run(run())


def test_a_late_update_shows_a_waiting_restored_card_in_its_place(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from coding_agent.tui.widgets.call import make_tool_widget

    app = _app(monkeypatch, tmp_path)

    async def run() -> None:
        async with app.run_test(size=SIZE) as pilot:
            card = make_tool_widget("bg-1", "bash", workspace=tmp_path)
            card.set_arguments({"command": "sleep 100", "background": True}, "")
            history = [UserMessage("start a job"), card, *_history(ROWS)]
            app._tools["bg-1"] = card
            _restore(app, history)
            await _settle(pilot)
            transcript = app.query_one("#transcript", TranscriptScroll)
            assert card.parent is None and card in transcript.earlier
            app.update_tool("bg-1", tool_name="bash", status="done", result="finished")
            await _settle(pilot)
            assert card.parent is transcript
            assert transcript.earlier == history[:1]
            ordered = list(transcript.children)
            assert ordered.index(card) < ordered.index(history[-1])

    asyncio.run(run())


def test_resume_swaps_the_skeleton_for_every_row_in_order(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    app = _app(monkeypatch, tmp_path)
    rows = _history(8)

    async def fake_load(agent: object, view: CodingAgentApp) -> list[Row]:
        transcript = view.query_one("#transcript", TranscriptScroll)
        assert isinstance(transcript.placeholder, TranscriptSkeleton)
        return rows

    async def no_subagents() -> None:
        return None

    monkeypatch.setattr("coding_agent.tui.history.load_session_history", fake_load)

    async def run() -> None:
        async with app.run_test(size=SIZE) as pilot:
            await pilot.pause()
            await app.workers.wait_for_complete()
            agent = SimpleNamespace(session_id="resumed", harness=SimpleNamespace(
                child_tasks={}, shutdown_children=no_subagents, inbox=FakeInbox()))
            app._agent = agent  # type: ignore[assignment]
            monkeypatch.setattr(app, "restore_subagents", no_subagents)
            app.clear_transcript(TranscriptSkeleton())
            await app.load_session_history().wait()
            await _settle(pilot)
            transcript = app.query_one("#transcript", TranscriptScroll)
            assert _shown(transcript) == rows
            assert transcript.placeholder is None
            assert not app.query(TranscriptSkeleton)
            assert any("Resumed session" in str(row.render()) for row in transcript.query(Notice))
            app._agent = None

    asyncio.run(run())


def test_waiting_lazy_rows_are_built_only_when_shown(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    app = _app(monkeypatch, tmp_path)
    built: list[str] = []

    def user(text: str) -> UserMessage:
        built.append(text)
        return UserMessage(text)

    rows = [LazyRow(user, (f"Question {index}",)) for index in range(PAGE_ROWS * 3)]

    async def run() -> None:
        async with app.run_test(size=SIZE) as pilot:
            _restore(app, rows)
            await _settle(pilot)
            transcript = app.query_one("#transcript", TranscriptScroll)
            assert built == [f"Question {index}" for index in range(PAGE_ROWS * 2, PAGE_ROWS * 3)]
            assert transcript.earlier == rows[: PAGE_ROWS * 2]
            transcript.show_earlier()
            await _settle(pilot)
            assert len(built) == PAGE_ROWS * 2
            assert [row.message_text for row in _shown(transcript)] == [f"Question {index}" for index in range(PAGE_ROWS, PAGE_ROWS * 3)]

    asyncio.run(run())
