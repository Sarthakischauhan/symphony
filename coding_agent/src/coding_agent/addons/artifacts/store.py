from __future__ import annotations

import hashlib
import json
import os
import re
import threading
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path

from coding_agent.addons.artifacts.kinds import ArtifactKind, kind_of, mime_of
from coding_agent.addons.persistence.files import safe_path, snapshot

SESSION_ID = re.compile(r"^[A-Za-z0-9._-]+$")
ARTIFACT_ID = re.compile(r"^[0-9a-f]{16}$")
INDEX = "index.json"
ROOT = Path(".symphony/artifacts")
SITE_ASSETS = {
    ".html", ".css", ".js", ".mjs", ".png", ".jpg", ".jpeg", ".webp", ".gif", ".svg",
    ".woff", ".woff2", ".ttf", ".otf", ".mp4", ".webm", ".ico", ".avif",
}


@dataclass(frozen=True)
class Manifest:
    """One artifact's latest version. ``entry`` is relative to the artifact folder."""

    id: str
    kind: ArtifactKind
    title: str
    created_at: str
    updated_at: str
    version: int
    tool_call_id: str
    source: str
    entry: str
    mime: str
    sha256: str
    size: int

    @property
    def archived(self) -> bool:
        return bool(re.fullmatch(rf"v{self.version}/[^/]+", self.entry))

    def to_json(self) -> dict[str, object]:
        return {**asdict(self), "kind": self.kind.value}

    @classmethod
    def from_json(cls, data: dict[str, object]) -> Manifest:
        def text(key: str) -> str:
            value = data.get(key)
            if not isinstance(value, str):
                raise ValueError(f"artifact manifest field {key!r} must be a string")
            return value

        def number(key: str) -> int:
            value = data.get(key)
            if not isinstance(value, int) or isinstance(value, bool):
                raise ValueError(f"artifact manifest field {key!r} must be an integer")
            return value

        return cls(
            id=text("id"), kind=ArtifactKind(text("kind")), title=text("title"),
            created_at=text("created_at"), updated_at=text("updated_at"), version=number("version"),
            tool_call_id=text("tool_call_id"), source=text("source"), entry=text("entry"),
            mime=text("mime"), sha256=text("sha256"), size=number("size"),
        )


def artifact_id(kind: ArtifactKind, source: str) -> str:
    return hashlib.sha256(f"{kind.value}:{source}".encode()).hexdigest()[:16]


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _read_json(path: Path) -> dict[str, object] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    if not isinstance(data, dict):
        raise ValueError(f"not a JSON object: {path}")
    return data


class ArtifactIndex:
    """Artifacts of the sessions under one sessions directory."""

    def __init__(self, sessions_root: Path, workspace: Path) -> None:
        self.sessions_root = Path(sessions_root).expanduser().resolve()
        self.workspace = workspace.resolve()

    def directory(self, session_id: str) -> Path:
        if session_id in {".", ".."} or not SESSION_ID.fullmatch(session_id):
            raise ValueError(f"invalid session_id: {session_id!r}")
        return safe_path(self.sessions_root, session_id, "artifacts")

    def manifests(self, session_id: str) -> list[Manifest]:
        """Every artifact of the session in creation order; empty before the first."""
        data = _read_json(safe_path(self.directory(session_id), INDEX))
        rows = data.get("artifacts") if data is not None else []
        if not isinstance(rows, list):
            raise ValueError("artifact index must hold a list")
        return [Manifest.from_json(row) for row in rows if isinstance(row, dict)]

    _lock = threading.Lock()

    def get(self, session_id: str, artifact: str) -> Manifest:
        if not ARTIFACT_ID.fullmatch(artifact):
            raise ValueError("invalid artifact id")
        for row in self.manifests(session_id):
            if row.id == artifact:
                return row
        raise KeyError(artifact)

    def entry_path(self, source: str) -> Path:
        path = Path(source).expanduser()
        if path.is_absolute():
            path = path.relative_to(self.workspace)
        parts = path.relative_to(ROOT).parts
        if len(parts) < 2 or any(part.startswith(".") or part == "node_modules" for part in parts):
            raise ValueError("expected .symphony/artifacts/<name>/<file>")
        entry = safe_path(self.workspace, str(path))
        if not entry.is_file() or entry.stat().st_nlink != 1:
            raise ValueError("expected a regular artifact file")
        return entry

    def present(self, session_id: str, path: str, kind: ArtifactKind, title: str) -> tuple[Manifest, bool]:
        entry = self.entry_path(path)
        if kind_of(entry) != kind:
            raise ValueError("artifact kind must match the file extension")
        source = entry.relative_to(self.workspace).as_posix()
        key = artifact_id(kind, str(entry))
        size = entry.stat().st_size
        if size > 20 * 1024 * 1024:
            raise ValueError("artifact exceeds 20 MiB")
        with entry.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        with self._lock:
            rows = self.manifests(session_id)
            previous = next((row for row in rows if row.id == key), None)
            now = _now()
            manifest = Manifest(
                id=key, kind=kind, title=title.strip() or (previous.title if previous else entry.name),
                created_at=previous.created_at if previous else now, updated_at=now,
                version=previous.version + 1 if previous else 1, tool_call_id="", source=source,
                entry=entry.name, mime=mime_of(kind, entry), sha256=digest, size=size,
            )
            if previous:
                rows[rows.index(previous)] = manifest
            else:
                rows.append(manifest)
            snapshot(safe_path(self.directory(session_id), INDEX), {"artifacts": [row.to_json() for row in rows]})
            return manifest, previous is None

    def file(self, session_id: str, artifact: str, relative: str) -> Path:
        row = self.get(session_id, artifact)
        if row.archived:
            version = re.match(r"v([1-9][0-9]*)/", relative)
            if not version or int(version[1]) > row.version:
                raise ValueError("unknown version")
            path = safe_path(self.directory(session_id), artifact, relative)
            if not path.is_file():
                raise ValueError("missing file")
            return path
        entry = self.entry_path(row.source)
        if artifact_id(row.kind, str(entry)) != artifact or entry.name != row.entry:
            raise ValueError("wrong workspace")
        if relative == row.entry:
            return entry
        if row.kind != ArtifactKind.HTML or Path(relative).suffix.lower() not in SITE_ASSETS:
            raise ValueError("unknown asset")
        return self.entry_path(str(safe_path(entry.parent, relative)))

    def files(self, row: Manifest, entry: Path) -> list[str]:
        if row.archived:
            return sorted(
                path.relative_to(entry.parent).as_posix()
                for path in entry.parent.rglob("*")
                if not path.is_symlink() and path.is_file()
            )
        names = [entry.name]
        if row.kind != ArtifactKind.HTML:
            return names
        for root, dirs, files in os.walk(entry.parent):
            dirs[:] = [name for name in dirs if not name.startswith(".") and name != "node_modules"]
            for name in files:
                path = Path(root) / name
                if path == entry or path.suffix.lower() not in SITE_ASSETS:
                    continue
                try:
                    self.entry_path(str(path))
                except (OSError, ValueError):
                    continue
                names.append(path.relative_to(entry.parent).as_posix())
        return sorted(names)
