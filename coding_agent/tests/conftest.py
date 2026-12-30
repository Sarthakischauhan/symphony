import asyncio
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = ROOT.parent

for src_path in (
    ROOT / "src",
    REPO_ROOT / "core_harness" / "src",
    REPO_ROOT / "core_ai" / "src",
):
    if str(src_path) not in sys.path:
        sys.path.insert(0, str(src_path))


@pytest.fixture(autouse=True)
def tui_tests_begin_after_startup(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """Hold ``run_test`` until the agent is built, so startup cannot overwrite what a test sets up.

    The app builds its agent on a thread. Mark a test ``during_startup`` to act before that finishes.
    """
    if request.node.get_closest_marker("during_startup") is not None:
        return
    from coding_agent.tui.app import CodingAgentApp

    run_test = CodingAgentApp.run_test

    @asynccontextmanager
    async def run_test_after_startup(app: CodingAgentApp, **options: Any) -> AsyncIterator[Any]:
        started = asyncio.Event()
        start_agent = app._start_agent

        def start() -> None:
            start_agent()
            started.set()

        monkeypatch.setattr(app, "_start_agent", start)
        async with run_test(app, **options) as pilot:
            await started.wait()
            await app.workers.wait_for_complete([worker for worker in app.workers if worker.group == "startup"])
            await pilot.pause()
            yield pilot

    monkeypatch.setattr(CodingAgentApp, "run_test", run_test_after_startup)
