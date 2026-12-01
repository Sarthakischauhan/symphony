"""Skeleton placeholders: bar geometry, the moving highlight, and the widget's timer."""

from __future__ import annotations

import asyncio

import pytest
from textual.app import App, ComposeResult

from coding_agent.tui.skeleton import BAR, Skeleton, skeleton_bar, skeleton_rows


def _colors(bar) -> list[str]:  # type: ignore[no-untyped-def]
    """The color of every cell in ``bar``."""
    colors: list[str] = []
    for span in bar.spans:
        colors += [str(span.style.color)] * (span.end - span.start)
    return colors


def test_a_bar_fills_exactly_its_width() -> None:
    for width in (0, 1, 7, 40):
        bar = skeleton_bar(width, step=5)
        assert bar.cell_len == width
        assert set(bar.plain) <= {BAR}


def test_the_highlight_moves_with_the_step() -> None:
    frames = [_colors(skeleton_bar(30, step)) for step in range(0, 30, 6)]
    assert len({tuple(frame) for frame in frames}) == len(frames)
    # Between sweeps the bar rests in one plain color.
    assert len(set(_colors(skeleton_bar(30, step=-20)))) == 1


def test_bars_of_one_block_sweep_together() -> None:
    """With a shared span, a short bar and a long one light the same cells at the same step."""
    for step in range(0, 60, 7):
        short = _colors(skeleton_bar(12, step, span=40))
        long = _colors(skeleton_bar(40, step, span=40))
        assert short == long[:12]


def test_rows_vary_in_length_and_fit() -> None:
    rows = skeleton_rows(50, 6)
    assert len(rows) == 6
    assert all(0 < row.cell_len <= 50 for row in rows)
    assert len({row.cell_len for row in rows}) > 1


class _Host(App[None]):
    def compose(self) -> ComposeResult:
        yield Skeleton(4, id="skeleton")


def test_widget_shimmers_while_mounted_and_stops_when_removed() -> None:
    app = _Host()

    async def run() -> None:
        async with app.run_test(size=(60, 10)) as pilot:
            skeleton = app.query_one(Skeleton)
            assert skeleton.size.height == 4
            await pilot.pause(0.3)
            assert skeleton.step > 0
            timer = skeleton._timer
            assert timer is not None
            await skeleton.remove()
            assert skeleton._timer is None

    asyncio.run(run())


def test_reduced_motion_keeps_the_bars_still(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SYMPHONY_REDUCED_MOTION", "1")
    app = _Host()

    async def run() -> None:
        async with app.run_test(size=(60, 10)) as pilot:
            await pilot.pause(0.3)
            skeleton = app.query_one(Skeleton)
            assert skeleton._timer is None and skeleton.step == 0

    asyncio.run(run())
