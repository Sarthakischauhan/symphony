from __future__ import annotations

import argparse
import asyncio
import os
import statistics
import tempfile
import time
from collections.abc import Awaitable, Callable, Sequence
from datetime import datetime, timezone
from pathlib import Path

from coding_agent.addons.persistence.jsonl import JsonlPersistence
from coding_agent.config.config import SandboxConfig
from coding_agent.sandbox.changes import session_diff
from coding_agent.sandbox.executor import Executor
from coding_agent.sandbox.workspaces import E2BWorkspaces

STEPS = ("cold start and clone", "time to first output byte", "diff", "pause", "resume to first output byte")


async def timed(work: Callable[[], Awaitable[object]]) -> float:
    started = time.perf_counter()
    await work()
    return time.perf_counter() - started


async def first_byte(executor: Executor) -> float:
    started = time.perf_counter()
    arrived: list[float] = []
    await executor.run("echo ready", executor.workspace, 60, lambda *_: arrived.append(time.perf_counter()))
    return arrived[0] - started


async def measure(workspaces: E2BWorkspaces, repo: str, session_id: str) -> dict[str, float]:
    started = time.perf_counter()
    session = await workspaces.create(session_id, repo, None)
    found = {STEPS[0]: time.perf_counter() - started}
    try:
        executor = session.executor
        found[STEPS[1]] = await first_byte(executor)
        await executor.run("echo changed > symphony-benchmark.txt", executor.workspace, 60)
        found[STEPS[2]] = await timed(lambda: session_diff(executor, session.base))
        found[STEPS[3]] = await timed(workspaces.close)
        started = time.perf_counter()
        resumed = await workspaces.attach(session_id)
        attached = time.perf_counter() - started
        found[STEPS[4]] = attached + await first_byte(resumed.executor)
    finally:
        await workspaces.delete(session_id)
    return found


def report(runs: Sequence[dict[str, float]], *, repo: str, template: str) -> str:
    lines = [
        f"Measured {datetime.now(timezone.utc):%Y-%m-%d %H:%M} UTC, {len(runs)} sandboxes one after another,",
        f"template `{template}`, repository `{repo}`.",
        "",
        "| Step | Median (s) | Fastest (s) | Slowest (s) |",
        "| --- | --- | --- | --- |",
    ]
    for step in STEPS:
        values = [run[step] for run in runs]
        lines.append(f"| {step} | {statistics.median(values):.2f} | {min(values):.2f} | {max(values):.2f} |")
    return "\n".join(lines)


async def benchmark(repo: str, template: str, runs: int) -> str:
    with tempfile.TemporaryDirectory(prefix="symphony-sandbox-bench-") as folder:
        workspaces = E2BWorkspaces(
            SandboxConfig(template=template, allowed_repos=[repo]), JsonlPersistence(Path(folder))
        )
        found = [await measure(workspaces, repo, f"bench-{number}") for number in range(runs)]
    return report(found, repo=repo, template=template)


def main() -> None:
    parser = argparse.ArgumentParser(description="Time E2B sandbox steps. Starts real sandboxes, which cost money.")
    parser.add_argument("--repo", default="Sarthakischauhan/symphony")
    parser.add_argument("--template", default=os.environ.get("SYMPHONY_E2B_TEMPLATE") or SandboxConfig().template)
    parser.add_argument("--runs", type=int, default=10)
    args = parser.parse_args()
    print(asyncio.run(benchmark(args.repo, args.template, args.runs)))


if __name__ == "__main__":
    main()
