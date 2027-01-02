from __future__ import annotations

import asyncio
import json
from datetime import date, datetime, timezone
from io import StringIO
from pathlib import Path

import pytest
from coding_agent.addons.persistence.jsonl import JsonlPersistence
from coding_agent.addons.persistence.stats import (
    DayStats,
    compute_year_stats,
    ensure_stats,
    format_compact_tokens,
    load_stats_days,
    record_usage,
)
from coding_agent.config.catalog import command_matches
from coding_agent.config.paths import stats_path
from coding_agent.tui.screens.stats import StatsModal, heatmap_level, heatmap_palette, render_stats_view
from coding_agent.tui.theme.palette import PaletteVariables, base_palette
from rich.console import Console
from textual.app import App


@pytest.mark.parametrize(
    ("tokens", "expected"),
    [
        (0, "0"),
        (842, "842"),
        (1_000, "1K"),
        (1_250, "1.2K"),
        (999_950, "1M"),
        (127_700_000, "127.7M"),
        (1_500_000_000, "1.5B"),
    ],
)
def test_format_compact_tokens(tokens: int, expected: str) -> None:
    assert format_compact_tokens(tokens) == expected


def test_stats_path_uses_symphony_home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("SYMPHONY_HOME", str(tmp_path))
    assert stats_path() == tmp_path.resolve() / "stats.json"


def test_record_usage_and_compute_year_stats(tmp_path: Path) -> None:
    target = tmp_path / "stats.json"
    record_usage(target, tokens=10_000, session_id="s1", model_id="openai:gpt-5.6-luna", day=date(2026, 3, 1))
    record_usage(target, tokens=5_000, session_id="s1", model_id="anthropic:claude-sonnet-4-6", day=date(2026, 3, 1))
    record_usage(target, tokens=2_000, session_id="", model_id="openai:gpt-5.6-sol", day=date(2026, 3, 2))
    record_usage(target, tokens=8_000, session_id="s2", model_id="openai:gpt-5.6-luna", day=date(2026, 3, 2))
    record_usage(target, tokens=4_000, session_id="s1", model_id="anthropic:claude-sonnet-4-6", day=date(2026, 3, 3))
    record_usage(target, tokens=1_000, session_id="s3", model_id="openai:gpt-5.6-luna", day=date(2026, 3, 10))
    record_usage(target, tokens=50_000, session_id="s-prev", model_id="gemini:gemini-3-pro", day=date(2025, 12, 31))

    raw = json.loads(target.read_text(encoding="utf-8"))
    assert raw["version"] == 1
    assert raw["days"]["2026-03-01"]["tokens"] == 15_000
    assert raw["days"]["2026-03-01"]["sessions"] == ["s1"]
    assert raw["days"]["2026-03-01"]["models"]["openai:gpt-5.6-luna"] == 10_000

    days = load_stats_days(target)
    stats_2026 = compute_year_stats(days, year=2026, today=date(2026, 6, 1))
    assert stats_2026.total_tokens == 30_000
    assert stats_2026.active_days == 4
    assert stats_2026.best_streak == 3
    assert stats_2026.sessions == 3
    assert stats_2026.available_years == (2025, 2026)
    assert [m.model_id for m in stats_2026.top_models] == [
        "openai:gpt-5.6-luna",
        "anthropic:claude-sonnet-4-6",
        "openai:gpt-5.6-sol",
    ]
    assert stats_2026.top_models[0].tokens == 19_000
    assert stats_2026.top_models[0].share == pytest.approx(19_000 / 30_000)

    stats_2025 = compute_year_stats(days, year=2025, today=date(2026, 6, 1))
    assert stats_2025.total_tokens == 50_000
    assert stats_2025.active_days == 1
    assert stats_2025.best_streak == 1
    assert stats_2025.sessions == 1
    assert stats_2025.top_models[0].model_id == "gemini:gemini-3-pro"


def test_ensure_stats_backfills_from_v2_sessions_once(tmp_path: Path) -> None:
    sessions_root = tmp_path / "tui" / "sessions" / "v2"
    session_dir = sessions_root / "sess-a"
    session_dir.mkdir(parents=True)
    ts = datetime(2026, 4, 10, 12, 0, tzinfo=timezone.utc).timestamp()
    events = [
        {
            "type": "usage",
            "payload": {
                "session_id": "sess-a",
                "run_id": "r1",
                "seq": 1,
                "total_tokens": 1200,
                "model_id": "openai:gpt-5.6-luna",
                "ts": ts,
            },
        },
        {
            "type": "usage",
            "payload": {
                "session_id": "sess-a",
                "run_id": "r1",
                "seq": 1,
                "total_tokens": 1200,
                "model_id": "openai:gpt-5.6-luna",
                "ts": ts,
            },
        },
        {
            "type": "usage",
            "payload": {
                "session_id": "child-1",
                "parent_id": "sess-a",
                "run_id": "r2",
                "seq": 1,
                "total_tokens": 300,
                "model_id": "openai:gpt-5.6-sol",
                "ts": ts,
            },
        },
    ]
    (session_dir / "events.jsonl").write_text(
        "\n".join(json.dumps(item) for item in events) + "\n",
        encoding="utf-8",
    )

    target = tmp_path / "stats.json"
    days = ensure_stats(target, session_roots=(sessions_root,))
    assert target.is_file()
    stats = compute_year_stats(days, year=2026, today=date(2026, 6, 1))
    assert stats.total_tokens == 1500
    assert stats.sessions == 1
    assert stats.active_days == 1
    assert [(m.model_id, m.tokens) for m in stats.top_models] == [
        ("openai:gpt-5.6-luna", 1200),
        ("openai:gpt-5.6-sol", 300),
    ]


def test_jsonl_persistence_records_usage_to_stats_file(tmp_path: Path) -> None:
    target = tmp_path / "stats.json"
    store = JsonlPersistence(tmp_path / "sessions", stats_file=target)
    ts = datetime(2026, 5, 2, 15, 0, tzinfo=timezone.utc).timestamp()

    async def _run() -> None:
        await store.append_event(
            event_type="usage",
            payload={
                "session_id": "root-1",
                "run_id": "run-1",
                "seq": 1,
                "total_tokens": 4_000,
                "model_id": "anthropic:claude-sonnet-4-6",
                "ts": ts,
            },
        )
        await store.append_event(
            event_type="usage",
            payload={
                "session_id": "root-1",
                "run_id": "run-1",
                "seq": 1,
                "total_tokens": 4_000,
                "model_id": "anthropic:claude-sonnet-4-6",
                "ts": ts,
            },
        )
        await store.append_event(
            event_type="usage",
            payload={
                "session_id": "child-1",
                "parent_id": "root-1",
                "run_id": "run-2",
                "seq": 1,
                "total_tokens": 1_000,
                "model_id": "openai:gpt-5.6-sol",
                "ts": ts,
            },
        )

    asyncio.run(_run())

    stats = compute_year_stats(load_stats_days(target), year=2026, today=date(2026, 6, 1))
    assert stats.total_tokens == 5_000
    assert stats.sessions == 1
    assert [(m.model_id, m.tokens) for m in stats.top_models] == [
        ("anthropic:claude-sonnet-4-6", 4_000),
        ("openai:gpt-5.6-sol", 1_000),
    ]


def test_render_stats_view_contains_expected_sections_and_no_opencode() -> None:
    days = {
        date(2026, 1, 15): DayStats(
            date(2026, 1, 15),
            50_000_000,
            ("s1", "s2"),
            (("openai:gpt-5.6-luna", 50_000_000),),
        ),
        date(2026, 1, 16): DayStats(
            date(2026, 1, 16),
            77_700_000,
            ("s3",),
            (("anthropic:claude-sonnet-4-6", 77_700_000),),
        ),
    }
    stats = compute_year_stats(days, year=2026, today=date(2026, 6, 1))
    assert heatmap_level(0, 100) == 0
    assert heatmap_level(100, 100) == 4

    for width in (116, 78):
        buf = StringIO()
        console = Console(file=buf, width=width, force_terminal=False)
        console.print(render_stats_view(stats, width=width))
        rendered = buf.getvalue()
        assert "symphony / stats" in rendered
        assert "Jan – Dec 2026" in rendered
        assert "TOKENS" in rendered
        assert "2 days" in rendered
        assert "best streak" in rendered
        assert "active days" in rendered
        assert "sessions" in rendered
        assert "MOST USED MODELS" in rendered
        assert "claude-sonnet-4-6" in rendered
        assert "gpt-5.6-luna" in rendered
        assert "opencode" not in rendered.lower()


def test_heatmap_palette_honors_theme_colors() -> None:
    light = base_palette("light")
    light_shades = heatmap_palette(light)
    assert len(light_shades) == 4
    assert light_shades[-1].lower() == light["accent"].lower()
    assert light_shades[0].lower() != light_shades[-1].lower()

    ansi = base_palette("dark-ansi")
    ansi_shades = heatmap_palette(ansi)
    assert ansi_shades[-1] == ansi["accent"]


def test_first_recorded_usage_backfills_historical_sessions_without_double_counting(tmp_path: Path) -> None:
    sessions_root = tmp_path / "sessions"
    old_session = sessions_root / "old-sess"
    old_session.mkdir(parents=True)
    old_ts = datetime(2026, 2, 1, 10, 0, tzinfo=timezone.utc).timestamp()
    (old_session / "events.jsonl").write_text(
        json.dumps({
            "type": "usage",
            "payload": {
                "session_id": "old-sess",
                "run_id": "r-old",
                "seq": 1,
                "total_tokens": 3_000,
                "model_id": "openai:gpt-5.6-luna",
                "ts": old_ts,
            },
        }) + "\n",
        encoding="utf-8",
    )

    target = tmp_path / "stats.json"
    store = JsonlPersistence(sessions_root, stats_file=target, stats_roots=(sessions_root,))
    new_ts = datetime(2026, 5, 2, 15, 0, tzinfo=timezone.utc).timestamp()

    async def _run() -> None:
        await store.append_event(
            event_type="usage",
            payload={
                "session_id": "new-sess",
                "run_id": "r-new",
                "seq": 1,
                "total_tokens": 2_000,
                "model_id": "anthropic:claude-sonnet-4-6",
                "ts": new_ts,
            },
        )

    asyncio.run(_run())

    stats = compute_year_stats(load_stats_days(target), year=2026, today=date(2026, 6, 1))
    assert stats.total_tokens == 5_000
    assert stats.sessions == 2
    assert stats.active_days == 2


def test_concurrent_backfill_and_record_usage_does_not_double_count(tmp_path: Path) -> None:
    sessions_root = tmp_path / "sessions"
    live_session = sessions_root / "live-sess"
    live_session.mkdir(parents=True)
    ts = datetime(2026, 5, 10, 12, 0, tzinfo=timezone.utc).timestamp()
    (live_session / "events.jsonl").write_text(
        json.dumps({
            "type": "usage",
            "payload": {
                "session_id": "live-sess",
                "run_id": "r1",
                "seq": 7,
                "total_tokens": 4_500,
                "model_id": "openai:gpt-5.6-luna",
                "ts": ts,
            },
        }) + "\n",
        encoding="utf-8",
    )

    target = tmp_path / "stats.json"
    ensure_stats(target, session_roots=(sessions_root,))
    record_usage(
        target,
        tokens=4_500,
        session_id="live-sess",
        model_id="openai:gpt-5.6-luna",
        ts=ts,
        event_session_id="live-sess",
        event_key=("r1", 7),
        session_roots=(sessions_root,),
    )

    stats = compute_year_stats(load_stats_days(target), year=2026, today=date(2026, 6, 1))
    assert stats.total_tokens == 4_500
    assert stats.sessions == 1


def test_readonly_stats_does_not_interrupt_persistence_and_reconciles(tmp_path: Path) -> None:
    sessions_root = tmp_path / "sessions"
    stats_dir = tmp_path / "stats-home"
    stats_dir.mkdir()
    target = stats_dir / "stats.json"
    store = JsonlPersistence(sessions_root, stats_file=target, stats_roots=(sessions_root,))
    ts1 = datetime(2026, 5, 2, 15, 0, tzinfo=timezone.utc).timestamp()
    ts2 = datetime(2026, 5, 2, 15, 5, tzinfo=timezone.utc).timestamp()

    async def _append(seq: int, tokens: int, ts: float) -> None:
        await store.append_event(
            event_type="usage",
            payload={
                "session_id": "s-ro",
                "run_id": "r1",
                "seq": seq,
                "total_tokens": tokens,
                "model_id": "openai:gpt-5.6-luna",
                "ts": ts,
            },
        )

    asyncio.run(_append(1, 3_000, ts1))
    assert compute_year_stats(load_stats_days(target), year=2026, today=date(2026, 6, 1)).total_tokens == 3_000

    stats_dir.chmod(0o555)
    try:
        asyncio.run(_append(2, 2_500, ts2))
        reconciled_readonly = compute_year_stats(
            ensure_stats(target, session_roots=(sessions_root,)),
            year=2026,
            today=date(2026, 6, 1),
        )
        assert reconciled_readonly.total_tokens == 5_500
        assert reconciled_readonly.sessions == 1
    finally:
        stats_dir.chmod(0o755)

    reconciled_persisted = compute_year_stats(
        ensure_stats(target, session_roots=(sessions_root,)),
        year=2026,
        today=date(2026, 6, 1),
    )
    assert reconciled_persisted.total_tokens == 5_500
    assert compute_year_stats(load_stats_days(target), year=2026, today=date(2026, 6, 1)).total_tokens == 5_500

    stats_dir.chmod(0o555)
    try:
        asyncio.run(_append(3, 1_500, ts2))
    finally:
        stats_dir.chmod(0o755)
    restarted_store = JsonlPersistence(sessions_root, stats_file=target, stats_roots=(sessions_root,))

    async def _append_restarted() -> None:
        await restarted_store.append_event(
            event_type="usage",
            payload={
                "session_id": "s-ro",
                "run_id": "r1",
                "seq": 4,
                "total_tokens": 1_000,
                "model_id": "openai:gpt-5.6-luna",
                "ts": ts2,
            },
        )

    asyncio.run(_append_restarted())
    assert compute_year_stats(load_stats_days(target), year=2026, today=date(2026, 6, 1)).total_tokens == 8_000


def test_reconciles_missed_session_even_after_another_session_updates_stats(tmp_path: Path) -> None:
    sessions_root = tmp_path / "sessions"
    stats_dir = tmp_path / "stats-home"
    stats_dir.mkdir()
    target = stats_dir / "stats.json"
    store_a = JsonlPersistence(sessions_root, stats_file=target, stats_roots=(sessions_root,))
    store_b = JsonlPersistence(sessions_root, stats_file=target, stats_roots=(sessions_root,))
    ts = datetime(2026, 5, 2, 15, 0, tzinfo=timezone.utc).timestamp()

    async def _append(store: JsonlPersistence, session_id: str, seq: int, tokens: int) -> None:
        await store.append_event(
            event_type="usage",
            payload={
                "session_id": session_id,
                "run_id": "r1",
                "seq": seq,
                "total_tokens": tokens,
                "model_id": "openai:gpt-5.6-luna",
                "ts": ts,
            },
        )

    asyncio.run(_append(store_a, "sess-a", 1, 2_000))
    stats_dir.chmod(0o555)
    try:
        asyncio.run(_append(store_a, "sess-a", 2, 3_000))
    finally:
        stats_dir.chmod(0o755)

    asyncio.run(_append(store_b, "sess-b", 1, 4_000))

    stats = compute_year_stats(
        ensure_stats(target, session_roots=(sessions_root,)),
        year=2026,
        today=date(2026, 6, 1),
    )
    assert stats.total_tokens == 9_000
    assert stats.sessions == 2


def test_render_stats_view_handles_year_9999_without_overflow() -> None:
    stats = compute_year_stats({}, year=9999, today=date(2026, 6, 1))
    buf = StringIO()
    console = Console(file=buf, width=116, force_terminal=False)
    console.print(render_stats_view(stats, width=116))
    rendered = buf.getvalue()
    assert "Jan – Dec 9999" in rendered


def test_stats_command_in_catalog() -> None:
    matched = [cmd.name for cmd in command_matches("/st")]
    assert "stats" in matched


def test_stats_modal_switches_years_and_closes() -> None:
    days = {
        date(2025, 11, 5): DayStats(date(2025, 11, 5), 25_000, ("s-old",)),
        date(2026, 3, 12): DayStats(date(2026, 3, 12), 1_200_000, ("s-new",)),
    }

    class HarnessApp(PaletteVariables, App[None]):
        pass

    async def _run() -> None:
        app = HarnessApp()
        async with app.run_test(size=(124, 40)) as pilot:
            modal = StatsModal(year=2026, days=days)
            app.push_screen(modal)
            await pilot.pause()
            assert modal._stats is not None
            assert modal._stats.year == 2026
            assert modal.query_one("#stats-header #modal-close") is not None

            await pilot.press("left")
            await pilot.pause()
            assert modal._stats.year == 2025

            await pilot.press("right")
            await pilot.pause()
            assert modal._stats.year == 2026

            await pilot.press("escape")
            await pilot.pause()
            assert len(app.screen_stack) == 1

    asyncio.run(_run())
