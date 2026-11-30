"""Waits for headless TUI benchmarks that do not pad samples.

``Pilot.pause()`` (and ``Pilot.press``) wait for the process to look idle by
sleeping in small steps, which adds tens of milliseconds to every sample.
These waits end as soon as the work is done.
"""

from __future__ import annotations

import asyncio

from textual.pilot import Pilot

# Handlers run by the first round can queue more messages; the second
# round waits for those too.
SETTLE_ROUNDS = 2
# Upper bound on waiting for a repaint, for a step that dirtied nothing.
REPAINT_TIMEOUT_S = 1.0


async def settle(pilot: Pilot[None]) -> None:
    """Wait until the screen's widgets and the app have handled what they were sent.

    ``Pilot._wait_for_screen`` covers the screen's widgets, not the app, where
    composer and menu handlers run. A callback queued on the app runs after
    the messages ahead of it.
    """
    for _ in range(SETTLE_ROUNDS):
        await pilot._wait_for_screen()
        reached = asyncio.Event()
        pilot.app.call_later(reached.set)
        await reached.wait()
    await pilot._wait_for_screen()


async def repainted(pilot: Pilot[None]) -> None:
    """``settle``, then wait for the screen refresh that paints the result."""
    await settle(pilot)
    painted = asyncio.Event()
    pilot.app.call_after_refresh(painted.set)
    try:
        await asyncio.wait_for(painted.wait(), REPAINT_TIMEOUT_S)
    except TimeoutError:
        pass  # nothing was dirty, so there was nothing to paint
    await settle(pilot)
