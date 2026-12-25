"""Session, model and artifact queries shared by the stdio host, Symphony Web and the TUI.

Every request carries a ``request_id`` and gets exactly one reply frame with the
same id (or an ``error`` frame with that id). The replies come from the session
store and model registry the live agent already owns, so hosts never read
Symphony's files themselves.
"""

from __future__ import annotations

import subprocess
from dataclasses import asdict
from pathlib import Path
from typing import TYPE_CHECKING

from core_ai.models import ModelInfo

from coding_agent.addons.artifacts.store import ArtifactIndex
from coding_agent.addons.persistence.active import active_session_ids
from coding_agent.addons.persistence.jsonl import JsonlPersistence
from coding_agent.addons.persistence.threads import thread_handle
from coding_agent.config.config import ensure_spawn_settings

if TYPE_CHECKING:
    from coding_agent.agent import CodingAgent

Frame = dict[str, object]
PROTOCOL_VERSION = 4
CAPABILITIES = [
    "runs", "resume", "interrupt", "input", "steer", "models", "images", "subagents", "commands",
    "sessions", "session_fork", "model_switch", "widget_fields", "artifacts",
]


def model_id(agent: CodingAgent) -> str:
    """The model the live harness runs with."""
    return agent.harness.model_id


def git_branch(workspace: Path) -> str:
    """Current branch name; empty outside a repository or on a detached HEAD."""
    try:
        result = subprocess.run(
            ["git", "branch", "--show-current"], cwd=workspace,
            capture_output=True, text=True, timeout=2, check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return result.stdout.strip() if result.returncode == 0 else ""


def ready_frame(agent: CodingAgent, workspace: Path, client: str) -> Frame:
    return {
        "type": "ready",
        "session_id": agent.session_id,
        "model": model_id(agent),
        "workspace": str(workspace),
        "branch": git_branch(workspace),
        "client": client,
        "protocol_version": PROTOCOL_VERSION,
        "capabilities": CAPABILITIES,
    }


def _store(agent: CodingAgent) -> JsonlPersistence:
    store = agent.persistence
    if not isinstance(store, JsonlPersistence):
        raise ValueError("this session store does not support browsing sessions")
    return store


async def session_summaries(store: JsonlPersistence) -> list[dict[str, object]]:
    """Parent sessions of the store's client, newest first, each marked ``active`` while a process holds it."""
    active = active_session_ids()
    return [
        {
            **asdict(item),
            "handle": thread_handle(item.session_id, item.first_message),
            "active": item.session_id in active,
        }
        for item in await store.list_sessions()
        if item.client == store.client
    ]


async def session_records(store: JsonlPersistence, session_id: str) -> dict[str, object]:
    """Transcript, journal events, and subagent children of one session."""
    store.session_dir(session_id)  # Validates the id before any read.
    transcript = await store.load_transcript(session_id=session_id)
    return {
        "messages": [message.model_dump(mode="json") for message in transcript],
        "events": [[kind, payload] for kind, payload in await store.load_events(session_id=session_id)],
        "children": await store.load_children(parent_session_id=session_id),
    }


async def session_list(agent: CodingAgent, request_id: str) -> Frame:
    return {"type": "sessions", "request_id": request_id, "sessions": await session_summaries(_store(agent))}


async def session_checkpoints(agent: CodingAgent, request_id: str, session_id: str) -> Frame:
    return {
        "type": "session_checkpoints", "request_id": request_id, "session_id": session_id,
        "checkpoints": await _store(agent).list_fork_checkpoints(session_id),
    }


async def session_fork(
    agent: CodingAgent, request_id: str, session_id: str, checkpoint_id: int | None,
) -> Frame:
    new_id, selected = await _store(agent).fork_session(session_id, checkpoint_id)
    return {
        "type": "event", "event": "session_created", "request_id": request_id,
        "payload": {"session_id": new_id, "source_session_id": session_id, "checkpoint_id": selected},
    }


async def session_history(agent: CodingAgent, request_id: str, session_id: str) -> Frame:
    return {
        "type": "session_history",
        "request_id": request_id,
        "session_id": session_id,
        **await session_records(_store(agent), session_id),
    }


def _artifacts(agent: CodingAgent) -> ArtifactIndex:
    if agent.artifacts is None:
        raise ValueError("this session store does not keep artifacts")
    return agent.artifacts


def artifact_list(agent: CodingAgent, request_id: str, session_id: str) -> Frame:
    """Every artifact's latest manifest, in creation order."""
    return {
        "type": "artifacts",
        "request_id": request_id,
        "session_id": session_id,
        "artifacts": [manifest.to_json() for manifest in _artifacts(agent).manifests(session_id)],
    }


def artifact_get(agent: CodingAgent, request_id: str, session_id: str, artifact_id: str) -> Frame:
    """One artifact's manifest, its folder on disk and its latest version's files."""
    store = _artifacts(agent)
    manifest = store.get(session_id, artifact_id)
    entry = store.file(session_id, artifact_id, manifest.entry)
    files = [entry.name]
    if manifest.archived:
        files = sorted(
            path.relative_to(entry.parent).as_posix()
            for path in entry.parent.rglob("*")
            if not path.is_symlink() and path.is_file()
        )
    return {
        "type": "artifact",
        "request_id": request_id,
        "session_id": session_id,
        "artifact": manifest.to_json(),
        "path": str(entry),
        "files": files,
    }


def switch_model(agent: CodingAgent, selected: str) -> ModelInfo:
    """Switch the live harness to ``selected``, as the TUI model picker does, and remember it."""
    namespaces = agent.registry.namespaces()
    known = {item.full_id: item for item in agent.registry.models() if item.provider in namespaces}
    info = known.get(selected)
    if info is None:
        raise ValueError(f"unknown model: {selected}")
    agent.harness.model_id = info.full_id
    if agent.learning_loop is not None:
        agent.learning_loop.model_id = info.full_id
    agent.config = ensure_spawn_settings(agent.workspace, config=agent.config, overrides={"last_model": info.full_id})
    return info


def select_model(agent: CodingAgent, request_id: str, selected: str) -> Frame:
    info = switch_model(agent, selected)
    return {
        "type": "model_selected",
        "request_id": request_id,
        "model": info.full_id,
        "context_limit": info.context_limit,
    }

