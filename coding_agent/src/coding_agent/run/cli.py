"""``symphony run --unattended [--detach] "<task>"`` and ``symphony --resume --continue``."""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path
from typing import Optional, Sequence

from coding_agent.addons.persistence.active import claim_session
from coding_agent.addons.persistence.jsonl import JsonlPersistence, sessions_dir
from coding_agent.agent import build_agent
from coding_agent.config.config import ensure_spawn_settings
from coding_agent.config.credentials import load_provider_env
from coding_agent.resources.usage import process_alive
from coding_agent.run.detach import detach
from coding_agent.run.interrupted import detached_run_pid, interrupted_session, resume_note, stop_orphaned_jobs
from coding_agent.run.log_sink import LogLineSink
from core_ai import has_configured_provider
from core_harness import CoreHarness, HarnessLimitExceeded, HarnessResult

REPLY_CONTINUATIONS = 3
OUTAGE_SECONDS = 3600.0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="symphony run", description="Run one task headless, with no human.")
    parser.add_argument("task", help="Task prompt")
    parser.add_argument(
        "--unattended",
        action="store_true",
        required=True,
        help="Required: auto-approve tools (approvals.deny still applies) and auto-answer ask_user",
    )
    parser.add_argument("--detach", action="store_true", help="Run in the background; print pid, log, session id")
    parser.add_argument("--model", default=None, help="provider:model id")
    parser.add_argument("--profile", default=None, help="Named agent profile")
    parser.add_argument("--workspace", default=".", help="Working directory (default: .)")
    parser.add_argument("--session-id", default=None, help="Session id to write (default: new)")
    return parser


def see_it_through(harness: CoreHarness) -> None:
    """Nobody is there to step in, so wait for background work, finish cut-off replies and sit out outages."""
    config = harness.config
    harness.config = config.model_copy(update={
        "wait_for_background": True,
        "max_reply_continuations": REPLY_CONTINUATIONS if config.max_reply_continuations is None
        else config.max_reply_continuations,
        "max_outage_seconds": OUTAGE_SECONDS if config.max_outage_seconds is None else config.max_outage_seconds,
    })


def run_task(workspace: Path, task: str, *, model: Optional[str] = None, session_id: Optional[str] = None,
             profile_name: Optional[str] = None, restarted: bool = False) -> int:
    load_provider_env(workspace)
    if not has_configured_provider():
        print("error: no provider credentials configured", file=sys.stderr)
        return 1
    agent = build_agent(
        workspace=workspace,
        sink=LogLineSink(),
        model_id=model,
        session_id=session_id,
        config=ensure_spawn_settings(workspace, overrides={"unattended": True}),
        client="run",
        profile_name=profile_name,
    )
    see_it_through(agent.harness)
    print(f"session {agent.session_id}", flush=True)
    lease = claim_session(
        agent.session_id,
        workspace=workspace,
        kind="run",
        model_id=agent.harness.model_id or (model or ""),
        label=task,
    )

    async def _run() -> HarnessResult:
        try:
            if restarted:
                await agent.harness.restore_children(agent.session_id, restart=True)
            result = await agent.run(task)
            await agent.wait_for_learning()
            return result
        finally:
            await agent.shutdown()

    try:
        result = asyncio.run(_run())
        print(result.output_text, flush=True)
        if result.approvals:
            names = ", ".join(sorted({call.name for call in result.approvals}))
            print(f"run paused: {names} needs approval, which symphony run cannot give", file=sys.stderr, flush=True)
            return 1
        if result.stop_reason != "completed":
            print(f"run ended early: the last reply stopped with {result.stop_reason}", file=sys.stderr, flush=True)
            return 1
    except HarnessLimitExceeded as exc:
        if exc.result is not None and exc.result.output_text:
            print(exc.result.output_text, flush=True)
        print(f"run stopped at a limit: {exc}", file=sys.stderr, flush=True)
        return 1
    except Exception as exc:
        print(f"run failed: {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)
        return 1
    finally:
        lease.release()
    return 0


def continue_interrupted(workspace: Path, *, model: Optional[str] = None) -> int:
    persistence = JsonlPersistence(sessions_dir())
    found = asyncio.run(interrupted_session(persistence))
    if found is None:
        print("nothing to continue: the most recent session was not interrupted mid-run")
        return 0
    summary, checkpoint = found
    pid = detached_run_pid(persistence, summary.session_id)
    if pid is not None and process_alive(pid):
        print(f"refusing to continue: detached run pid {pid} is still alive", file=sys.stderr)
        return 1
    stopped = stop_orphaned_jobs(checkpoint.metadata.get("background_jobs"))
    print(f"continuing interrupted session {summary.session_id} unattended", flush=True)
    return run_task(workspace, resume_note(summary, checkpoint, stopped), model=model, session_id=summary.session_id,
                    restarted=True)


def main(argv: Sequence[str]) -> int:
    argv = list(argv)
    args = build_parser().parse_args(argv)
    workspace = Path(args.workspace).expanduser().resolve()
    if args.detach:
        return detach([arg for arg in argv if arg != "--detach"], workspace)
    return run_task(workspace, args.task, model=args.model, session_id=args.session_id, profile_name=args.profile)
