"""Offline, one fresh interpreter per sample. Run with uv run python bench/tui_startup.py."""

from __future__ import annotations

import asyncio
import gc
import json
import os
import tempfile
import time
from pathlib import Path


async def measure(root: Path) -> dict[str, float]:
    started = time.perf_counter()
    from coding_agent.tui.app import CodingAgentApp

    app = CodingAgentApp(workspace=root, model_id="openai:gpt-4o")
    marks = {}
    gaps = []
    original_start = app._start_agent

    def start():
        marks["refresh_ms"] = (time.perf_counter() - started) * 1000
        original_start()

    async def offline():
        pass

    async def heartbeat():
        last = time.perf_counter()
        while app._agent is None:
            await asyncio.sleep(.005)
            now = time.perf_counter()
            gaps.append((now - last) * 1000)
            last = now

    app._start_agent = start
    app._refresh_model_catalog = offline
    pulse = asyncio.create_task(heartbeat())
    async with app.run_test(size=(110, 32)):
        await asyncio.wait_for(pulse, 15)
        marks["ready_ms"] = (time.perf_counter() - started) * 1000
        marks["max_gap_ms"] = max(gaps)
        painted = asyncio.Event()
        app.set_assistant = lambda *args, **kwargs: painted.set()
        sent = time.perf_counter()
        app._presenter.handle("text_delta", {"delta": "Hello"})
        await asyncio.wait_for(painted.wait(), 2)
        marks["first_dispatch_ms"] = (time.perf_counter() - sent) * 1000

    from coding_agent.addons.persistence.jsonl import JsonlPersistence
    from coding_agent.tui import history

    store = JsonlPersistence(root / "sessions")
    directory = store.session_dir("bench")
    directory.mkdir(parents=True, exist_ok=True)
    with (directory / "events.jsonl").open("w") as out:
        for seq in range(10000):
            kind = "run_started" if seq % 100 == 0 else "tool_execution_output"
            print(json.dumps({"type": kind, "payload": {"run_id": "r", "seq": seq, "delta": "x"}}), file=out)
    gc.collect()
    before = time.perf_counter()
    options = {"kinds": history.HISTORY_EVENTS} if hasattr(history, "HISTORY_EVENTS") else {}
    rows = await store.load_events(session_id="bench", **options)
    await store.load_children(parent_session_id="bench")
    assert sum(kind == "run_started" for kind, _ in rows) == 100
    marks["history_read_ms"] = (time.perf_counter() - before) * 1000
    return {key: round(value, 2) for key, value in marks.items()}


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as home:
        os.environ.clear()
        os.environ.update(HOME=home, SYMPHONY_HOME=home, OPENAI_API_KEY="offline", PATH=os.defpath)
        print(json.dumps(asyncio.run(measure(Path(home)))))
