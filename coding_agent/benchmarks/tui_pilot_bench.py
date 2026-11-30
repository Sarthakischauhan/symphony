"""Headless TUI benchmark: long-session mount, scroll, typing and menus.

Not a test; pytest does not collect it. CI runs it and uploads the JSON as an
artifact; no number fails a build.

    python coding_agent/benchmarks/tui_pilot_bench.py --out tui.json

Imports ``coding_agent`` from the interpreter that runs it, so the same file
measures any installed checkout. ``HOME``, ``SYMPHONY_HOME`` and the XDG
directories point at a temporary directory before anything is imported.

Timings never use ``Pilot.pause()``: it waits for the app to look idle in
20 ms sleeps, which pads every sample. Each step instead waits for the
screen and its widgets to finish the messages it queued
(``Pilot._wait_for_screen`` plus a callback queued on the app), and for the row it is about to show to be
mounted, polling every 1 ms. Keys are posted as driver ``Key`` events rather
than through ``Pilot.press``, whose idle waits pad every key the same way.

  mount N    append N/2 user and N/2 finished assistant messages in one batch,
             until the newest is mounted
  scroll     scroll that transcript to the top until the oldest message is
             mounted, then back to the end until the newest is
  keypress   one character typed into the composer
  slash      press ``/`` in an empty composer until the command menu is up
  model      type ``/model `` until the model list is up

The first run of each metric is a warm-up and is discarded.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import statistics
import tempfile
import time
from pathlib import Path

_HOME = Path(tempfile.mkdtemp(prefix="symphony-tui-bench-"))
os.environ.update(
    HOME=str(_HOME),
    SYMPHONY_HOME=str(_HOME / "symphony"),
    XDG_CACHE_HOME=str(_HOME / ".cache"),
    XDG_CONFIG_HOME=str(_HOME / ".config"),
    XDG_DATA_HOME=str(_HOME / ".local/share"),
    OPENAI_API_KEY="sk-bench-not-real",
    SYMPHONY_NO_UPDATE_CHECK="1",
    TEXTUAL_ANIMATIONS="none",
)

from textual import events  # noqa: E402
from textual.pilot import Pilot  # noqa: E402
from textual.widget import Widget  # noqa: E402

from coding_agent.tui.app import CodingAgentApp  # noqa: E402
from pilot_wait import settle  # noqa: E402
from coding_agent.tui.transcript import UserMessage  # noqa: E402

SIZE = (110, 40)
TYPED = "hello-world-typing"
# Polling outside timed steps: up to 10 s for the agent, 2 s for a row.
POLL_S = 0.001
STARTUP_POLLS = 10_000
SHOWN_POLLS = 2_000
_KEY_NAMES = {" ": "space", "/": "slash", "-": "minus"}


def percentile(values: list[float], pct: float) -> float:
    ordered = sorted(values)
    rank = (len(ordered) - 1) * pct / 100
    low = int(rank)
    high = min(low + 1, len(ordered) - 1)
    return ordered[low] + (ordered[high] - ordered[low]) * (rank - low)


def summary(name: str, ms: list[float]) -> dict[str, float]:
    row = {
        "median_ms": statistics.median(ms),
        "p95_ms": percentile(ms, 95),
        "mean_ms": statistics.mean(ms),
        "min_ms": min(ms),
        "max_ms": max(ms),
        "n": len(ms),
    }
    print(f"{name:<22} median={row['median_ms']:8.2f} ms  p95={row['p95_ms']:8.2f} ms  n={row['n']}")
    return row


def new_app() -> CodingAgentApp:
    return CodingAgentApp(workspace=Path(tempfile.mkdtemp(prefix="ws-", dir=_HOME)))


async def started(pilot: Pilot[None]) -> None:
    """Reach a steady first screen with the agent built, outside any timing.

    The agent is built after the first paint, so wait for it here rather than
    let it land inside a measured step. Sleeping is fine: nothing is timed yet.
    """
    app = pilot.app
    for _ in range(STARTUP_POLLS):
        await pilot._wait_for_screen()
        if app._agent is not None:
            return
        await asyncio.sleep(POLL_S)
    raise RuntimeError("the agent did not start")


async def shown(pilot: Pilot[None], row: Widget) -> None:
    """Wait until ``row`` is mounted, polling every ``POLL_S`` seconds.

    A virtualized transcript mounts rows after the screen refresh that follows
    a scroll, so the step is over only when the row it scrolled to is there.
    """
    await settle(pilot)
    for _ in range(SHOWN_POLLS):
        if row.is_mounted and row.parent is not None:
            return
        await asyncio.sleep(POLL_S)
        await settle(pilot)
    raise RuntimeError("the row never mounted")


async def type_key(pilot: Pilot[None], char: str) -> None:
    """Deliver one typed character the way the terminal driver does, then wait.

    ``Pilot.press`` adds ``wait_for_idle`` sleeps around every key, which
    would swamp the work a keypress causes.
    """
    pilot.app.post_message(events.Key(_KEY_NAMES.get(char, char), char))
    await settle(pilot)


def mount_history(app: CodingAgentApp, messages: int) -> tuple[Widget, Widget]:
    """Append ``messages`` rows the way a live session does; return the first and last."""
    first = last = None
    with app.batch_update():
        for index in range(messages // 2):
            user = UserMessage(f"User message {index}: please look at module_{index}.py and explain it.")
            app._mount_transcript(user)
            app.set_assistant(f"Assistant reply {index}. " + "This is a short paragraph about the module. " * 4, new=True)
            app.finish_assistant()
            first = first or user
            last = app._assistant
    assert first is not None and last is not None
    return first, last


async def bench_history(messages: int, runs: int) -> dict[str, dict[str, float]]:
    mount: list[float] = []
    scroll: list[float] = []
    for run in range(runs + 1):
        app = new_app()
        async with app.run_test(size=SIZE) as pilot:
            await started(pilot)
            start = time.perf_counter()
            first, last = mount_history(app, messages)
            await shown(pilot, last)
            mounted = (time.perf_counter() - start) * 1000
            transcript = app.query_one("#transcript")
            start = time.perf_counter()
            transcript.scroll_home(animate=False)
            await shown(pilot, first)
            transcript.scroll_end(animate=False)
            await shown(pilot, last)
            scrolled = (time.perf_counter() - start) * 1000
        if run:
            mount.append(mounted)
            scroll.append(scrolled)
    return {
        f"mount {messages} messages": summary(f"mount {messages} messages", mount),
        f"scroll {messages} messages": summary(f"scroll {messages} messages", scroll),
    }


async def bench_typing(runs: int) -> dict[str, dict[str, float]]:
    keypress: list[float] = []
    slash: list[float] = []
    model: list[float] = []
    for run in range(runs + 1):
        app = new_app()
        async with app.run_test(size=SIZE) as pilot:
            await started(pilot)
            prompt = app.query_one("#prompt")
            for char in TYPED:
                start = time.perf_counter()
                await type_key(pilot, char)
                if run:
                    keypress.append((time.perf_counter() - start) * 1000)
            prompt.clear()
            await settle(pilot)
            start = time.perf_counter()
            await type_key(pilot, "/")
            if run:
                slash.append((time.perf_counter() - start) * 1000)
            prompt.clear()
            await settle(pilot)
            start = time.perf_counter()
            for char in "/model ":
                await type_key(pilot, char)
            if run:
                model.append((time.perf_counter() - start) * 1000)
    return {
        "keypress": summary("keypress", keypress),
        "open slash menu": summary("open slash menu", slash),
        "type /model": summary("type /model", model),
    }


async def run(args: argparse.Namespace) -> dict[str, dict[str, float]]:
    report: dict[str, dict[str, float]] = {}
    for messages in args.messages or (300, 500):
        report.update(await bench_history(messages, args.runs))
    report.update(await bench_typing(args.runs))
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--messages", type=int, action="append", help="history size (repeatable); default 300 and 500")
    parser.add_argument("--runs", type=int, default=10)
    parser.add_argument("--out", type=Path, default=Path("tui-bench.json"))
    args = parser.parse_args()
    report = asyncio.run(run(args))
    args.out.write_text(json.dumps(report, indent=2) + "\n")


if __name__ == "__main__":
    main()
