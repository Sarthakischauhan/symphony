"""Exit as soon as the TUI is ready. ``boot_bench.py`` times this process.

``input`` (the default): ``App.run_test`` has started the app, the first
screen has processed its startup messages, and ``#prompt`` has focus, so
typed keys reach the composer.

``agent``: the agent has also been built, so Enter would start a turn. The
TUI builds the agent after its first paint; keys typed before then wait in
the composer.

Either way the process leaves with ``os._exit(0)`` so shutdown is not part of
the measurement. Imports ``coding_agent`` from the interpreter that runs it,
so the same file measures any installed checkout; it does not touch
``sys.path``.

    python boot_ready_probe.py WORKSPACE [input|agent]
"""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

# Each poll waits for the screen's queued messages (input) or sleeps POLL_S
# (agent); together they bound a probe that never gets ready to about 10 s.
PROMPT_POLLS = 200
AGENT_POLLS = 10_000
POLL_S = 0.001


async def _until_ready(workspace: Path, until: str) -> None:
    from coding_agent.tui.app import CodingAgentApp

    app = CodingAgentApp(workspace=workspace)
    async with app.run_test(size=(110, 40)) as pilot:
        prompt = app.query_one("#prompt")
        for _ in range(PROMPT_POLLS):
            if prompt.has_focus:
                break
            await pilot._wait_for_screen()
        else:
            print("prompt never took focus", file=sys.stderr)
            os._exit(1)
        if until == "agent":
            for _ in range(AGENT_POLLS):
                if app._agent is not None:
                    break
                await asyncio.sleep(POLL_S)
            else:
                print("the agent never started", file=sys.stderr)
                os._exit(1)
        os._exit(0)


def main() -> None:
    """Start the TUI on the workspace in ``argv[1]`` and exit once it reaches the readiness in ``argv[2]``."""
    workspace = Path(sys.argv[1] if len(sys.argv) > 1 else ".").resolve()
    until = sys.argv[2] if len(sys.argv) > 2 else "input"
    if until not in {"input", "agent"}:
        raise SystemExit(f"unknown readiness {until!r}; use input or agent")
    asyncio.run(_until_ready(workspace, until))


if __name__ == "__main__":
    main()
