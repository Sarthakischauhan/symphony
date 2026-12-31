"""Decide whether the most recent session is an interrupted run worth continuing."""

from __future__ import annotations

import json
import os
import signal
from typing import Optional

from core_harness.types import CUT_OFF_REASONS

from coding_agent.addons.persistence.files import safe_path
from coding_agent.addons.persistence.jsonl import JsonlPersistence, SessionSummary
from core_harness import Checkpoint


async def interrupted_session(persistence: JsonlPersistence) -> Optional[tuple[SessionSummary, Checkpoint]]:
    sessions = await persistence.list_sessions()
    if not sessions:
        return None
    checkpoint = await persistence.load_checkpoint(session_id=sessions[0].session_id)
    if checkpoint is None:
        return None
    cut_off = checkpoint.metadata.get("stop_reason") in CUT_OFF_REASONS
    return (sessions[0], checkpoint) if cut_off or checkpoint.status in {"running", "failed"} else None


def detached_run_pid(persistence: JsonlPersistence, session_id: str) -> Optional[int]:
    try:
        path = safe_path(persistence.session_dir(session_id), "run.json")
    except ValueError:
        return None
    if not path.is_file():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(payload, dict):
        return None
    pid = payload.get("pid")
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 1:
        return None
    return pid


def stop_orphaned_jobs(jobs: object) -> list[str]:
    stopped = []
    for job_id, pid in jobs.items() if isinstance(jobs, dict) else []:
        if not isinstance(pid, int) or pid <= 1:
            continue
        try:
            os.killpg(pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            continue
        stopped.append(f"{job_id} (pid {pid})")
    return stopped


def resume_note(summary: SessionSummary, checkpoint: Checkpoint, stopped: list[str]) -> str:
    goal = checkpoint.metadata.get("goal") or summary.first_message
    return (
        f"previous run was interrupted at {summary.updated_at}; "
        f"background jobs {', '.join(stopped) or 'none'} were stopped; "
        f"continue toward the original task: {goal}"
    )
