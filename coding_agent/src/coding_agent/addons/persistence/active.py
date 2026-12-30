"""Live registry of Symphony processes that currently own a session.

Resume should not offer a conversation another process is still using. Each
session a process holds (a :class:`SessionLease`) writes one small JSON file
under ``~/.symphony/active`` and removes it on release. A file whose process
is gone is stale and ignored. Older versions wrote one ``<pid>.json`` per
process; those files are still read.
"""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import IO, Any


def active_dir() -> Path:
    from coding_agent.config.paths import symphony_dir

    target = symphony_dir() / "active"
    target.mkdir(parents=True, exist_ok=True)
    return target


@dataclass(frozen=True)
class ActiveSession:

    session_id: str
    pid: int
    kind: str
    workspace: str
    model_id: str = ""
    label: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "session_id": self.session_id,
            "pid": self.pid,
            "kind": self.kind,
            "workspace": self.workspace,
            "model_id": self.model_id,
            "label": self.label,
        }


class SessionLease:

    def __init__(self, record: ActiveSession, handle: IO[str], path: Path) -> None:
        self.record = record
        self._handle: IO[str] | None = handle
        self._path = path

    @property
    def session_id(self) -> str:
        return self.record.session_id

    def release(self) -> None:
        handle, self._handle = self._handle, None
        if handle is None:
            return
        self._path.unlink(missing_ok=True)
        handle.close()


def claim_session(
    session_id: str,
    *,
    workspace: str | Path,
    kind: str,
    model_id: str = "",
    label: str = "",
) -> SessionLease:
    import fcntl

    digest = hashlib.sha256(session_id.encode()).hexdigest()
    handle = (active_dir() / f"{digest}.lock").open("a")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if any(item.session_id == session_id and item.pid != os.getpid() for item in list_active()):
            raise RuntimeError("Session is owned by another live Symphony process")
    except (OSError, RuntimeError) as exc:
        handle.close()
        raise RuntimeError("Session is owned by another live Symphony process") from exc
    record = ActiveSession(
        session_id=session_id,
        pid=os.getpid(),
        kind=kind,
        workspace=str(workspace),
        model_id=model_id,
        label=label,
    )
    path = active_dir() / f"{record.pid}-{digest}.json"
    temporary = path.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(record.as_dict()), encoding="utf-8")
    temporary.replace(path)
    return SessionLease(record, handle, path)


def _load(path: Path) -> ActiveSession | None:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(payload, dict):
        return None
    session_id = str(payload.get("session_id") or "")
    try:
        pid = int(payload.get("pid") or 0)
    except (TypeError, ValueError):
        return None
    if not session_id or pid <= 0:
        return None
    return ActiveSession(
        session_id=session_id,
        pid=pid,
        kind=str(payload.get("kind") or "agent"),
        workspace=str(payload.get("workspace") or ""),
        model_id=str(payload.get("model_id") or ""),
        label=str(payload.get("label") or ""),
    )


def list_active(*, include_dead: bool = False) -> list[ActiveSession]:
    from coding_agent.resources.usage import process_alive

    records: list[ActiveSession] = []
    for path in sorted(active_dir().glob("*.json")):
        record = _load(path)
        if record is None:
            continue
        if process_alive(record.pid):
            records.append(record)
            continue
        if include_dead:
            records.append(record)
            continue
        try:
            path.unlink()
        except OSError:
            pass
    return records


def active_session_ids() -> set[str]:
    return {record.session_id for record in list_active()}
