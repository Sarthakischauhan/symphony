"""Session store, format v2: one folder per session.

    <root>/<session_id>/
      messages.jsonl   the conversation: messages, compaction boundaries, completed-turn marks
      events.jsonl     the control-plane journal (never token deltas) plus ``collected`` overlays
      session.json     manifest: client, title, counts, latest checkpoint, costs, lineage
      images/          image blobs referenced from both logs

The logs only grow; ``session.json`` is replaced atomically. Each session has
one writer at a time (an ``flock`` on ``.lock``). Sessions saved before v2 live
outside this root and are not read.
"""

from __future__ import annotations

import asyncio
import fcntl
import json
import logging
import os
import re
import tempfile
import threading
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Dict, Iterator, List, Mapping, Optional

from core_ai.content import text_from_content
from core_ai.types import Message

from coding_agent.addons.persistence.collection import (
    COLLECTABLE_EVENT_TYPES,
    TERMINAL_EVENT_TYPES,
    EventKey,
    event_key,
    is_collected,
)
from coding_agent.addons.persistence.files import archive, fsync_dir, hydrate, publish, safe_path, snapshot
from coding_agent.stats import record_usage
from core_harness import COMPACTED_CONTEXT_MARK, Checkpoint

if TYPE_CHECKING:
    from coding_agent.widget_fields import EventFields

FORMAT_VERSION = 2
SKIP_EVENTS = frozenset({"text_delta", "reasoning_delta", "tool_call_delta"})
_MESSAGE_FIELDS = ("role", "content", "tool_calls", "tool_call_id", "tool_call_metadata")
_SESSION_ID = re.compile(r"^[A-Za-z0-9._-]+$")
_LOGGER = logging.getLogger(__name__)


def sessions_dir(*, client: str = "") -> Path:
    """The v2 session root. The TUI keeps its own, so resume never lists other products' chats."""
    from coding_agent.config.paths import symphony_dir

    root = symphony_dir() / ("tui/sessions" if client == "tui" else "sessions") / f"v{FORMAT_VERSION}"
    root.mkdir(parents=True, exist_ok=True)
    return root


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _payload(message: Message | Mapping[str, Any]) -> Dict[str, Any]:
    data = message.model_dump() if isinstance(message, Message) else message
    payload = {name: data.get(name) for name in _MESSAGE_FIELDS}
    if data.get("provider_state") is not None:
        payload["provider_state"] = data["provider_state"]
    if data.get("id") is not None:
        payload["id"] = data["id"]
    return payload


def _is_compaction_summary(payload: Mapping[str, Any]) -> bool:
    return text_from_content(payload.get("content") or "").startswith(COMPACTED_CONTEXT_MARK)


@dataclass(frozen=True)
class SessionSummary:
    """One row of the session picker."""

    session_id: str
    updated_at: str
    message_count: int = 0
    first_message: str = ""
    client: str = ""


@dataclass
class _Log:
    """An append-only JSONL file, parsed once and then read from where it left off.

    Only complete lines are consumed. A torn last line from a crash is skipped,
    and the next append starts on a fresh line so it cannot swallow the record.
    """

    path: Path
    on_record: Callable[[Dict[str, Any]], None] = lambda record: None
    size: int = 0
    records: List[Dict[str, Any]] = field(default_factory=list)

    def read(self) -> List[Dict[str, Any]]:
        size = self.path.stat().st_size if self.path.is_file() else 0
        if size > self.size:
            with self.path.open("rb") as handle:
                handle.seek(self.size)
                chunk = handle.read(size - self.size)
            complete = chunk[: chunk.rfind(b"\n") + 1]
            for line in complete.splitlines():
                try:
                    record = json.loads(line)
                except ValueError:
                    continue
                if isinstance(record, dict):
                    self.records.append(record)
                    self.on_record(record)
            self.size += len(complete)
        return self.records

    def append(self, records: List[Dict[str, Any]]) -> None:
        if not records:
            return
        self.read()
        torn = self.path.is_file() and self.path.stat().st_size > self.size
        payload = (b"\n" if torn else b"") + "".join(
            json.dumps(record, ensure_ascii=False) + "\n" for record in records).encode()
        _append(self.path, payload)
        self.read()

    @property
    def next_seq(self) -> int:
        return max((record.get("seq", 0) for record in self.read() if isinstance(record.get("seq"), int)),
                   default=0) + 1


def _append(path: Path, payload: bytes) -> None:
    """Append and fsync; the directory is fsynced only when this created the file."""
    created = not path.exists()
    flags = os.O_APPEND | os.O_CREAT | os.O_WRONLY | os.__dict__.get("O_NOFOLLOW", 0)
    fd = os.open(path, flags, 0o644)
    try:
        view = memoryview(payload)
        while view:
            view = view[os.write(fd, view):]
        os.fsync(fd)
    finally:
        os.close(fd)
    if created:
        fsync_dir(path.parent)


class _Session:
    """One session folder and the views derived from its two logs."""

    def __init__(self, directory: Path) -> None:
        self.dir = directory
        self.event_keys: set[EventKey] = set()
        self.collected: set[EventKey] = set()
        self.collectable: Dict[str, List[EventKey]] = {}
        self.latest_terminal_run = ""
        self.messages = _Log(safe_path(directory, "messages.jsonl"))
        self.events = _Log(safe_path(directory, "events.jsonl"), self._index_event)

    def _index_event(self, record: Dict[str, Any]) -> None:
        kind, payload = str(record.get("type") or ""), record.get("payload") or {}
        key = event_key(payload)
        if key is None:
            return
        self.event_keys.add(key)
        run_id = key[0]
        if kind == "collected" or is_collected(payload):
            self.collected.add(key)
        elif kind == "run_started":
            self.collectable.setdefault(run_id, [])
        elif kind in TERMINAL_EVENT_TYPES:
            self.latest_terminal_run = run_id
        elif kind in COLLECTABLE_EVENT_TYPES and run_id in self.collectable:
            self.collectable[run_id].append(key)

    def transcript(self) -> List[Dict[str, Any]]:
        """Every message ever saved, including those before a compaction."""
        return [record["message"] for record in self.messages.read() if "message" in record]

    def context(self) -> List[Dict[str, Any]]:
        """The model context: after the latest compaction, its system prompt, summary and later messages."""
        records = self.messages.read()
        boundary = next((index for index in range(len(records) - 1, -1, -1) if "compaction" in records[index]), None)
        if boundary is None:
            return self.transcript()
        compaction = records[boundary]["compaction"]
        head = [item for item in (compaction.get("system"), compaction.get("summary")) if isinstance(item, dict)]
        return head + [record["message"] for record in records[boundary + 1:] if "message" in record]

    def compactions(self) -> List[Dict[str, Any]]:
        return [{"seq": record.get("seq"), **record["compaction"]} for record in self.messages.read()
                if "compaction" in record]

    def fork_points(self) -> List[tuple[int, int]]:
        """``(record index, messages before it)`` for each completed turn."""
        points, count = [], 0
        for index, record in enumerate(self.messages.read()):
            count += "message" in record
            if "turn" in record:
                points.append((index, count))
        return points


class JsonlPersistence:
    """The coding agent's ``Persistence``: conversations, checkpoints and the event journal."""

    def __init__(
        self,
        root: str | Path,
        *,
        stats_file: Path | None = None,
        stats_roots: tuple[Path, ...] | None = None,
    ) -> None:
        self.root = Path(root).expanduser().resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.stats_file = Path(stats_file).expanduser().resolve() if stats_file is not None else None
        self.stats_roots = tuple(stats_roots) if stats_roots is not None else (self.root,)
        self._lock = threading.RLock()
        self._sessions: Dict[str, _Session] = {}
        self._active: set[str] = set()
        self._held: Dict[str, list[int]] = {}
        self.client = ""  # Product that owns new sessions ("tui", "zeron", ...).
        # Product fields (goal, background jobs) merged into every checkpoint.
        self.checkpoint_metadata: Callable[[], Dict[str, Any]] = dict
        # Widget fields journaled with each event; ``build_agent`` sets it.
        self.fields: EventFields | None = None

    # --- folders, locks, manifest --------------------------------------------------

    def session_dir(self, session_id: str) -> Path:
        if session_id in {".", ".."} or not _SESSION_ID.fullmatch(session_id):
            raise ValueError(f"invalid session_id: {session_id!r}")
        return safe_path(self.root, session_id)

    def _session(self, session_id: str) -> _Session:
        self._active = {session_id, *self._held}
        if len(self._sessions) > len(self._active):
            for idle in [key for key in self._sessions if key not in self._active]:
                del self._sessions[idle]
        if session_id not in self._sessions:
            self._sessions[session_id] = _Session(self.session_dir(session_id))
        return self._sessions[session_id]

    @contextmanager
    def _writing(self, session_id: str) -> Iterator[_Session]:
        """This thread and process own the session's files until the block ends (reentrant)."""
        with self._lock:
            held = self._held.get(session_id)
            if held is None:
                directory = self.session_dir(session_id)
                directory.mkdir(parents=True, exist_ok=True)
                fd = os.open(safe_path(directory, ".lock"), os.O_CREAT | os.O_RDWR, 0o644)
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX)
                except BaseException:
                    os.close(fd)
                    raise
                held = self._held[session_id] = [fd, 0]
            held[1] += 1
            try:
                yield self._session(session_id)
            finally:
                held[1] -= 1
                if not held[1]:
                    del self._held[session_id]
                    try:
                        fcntl.flock(held[0], fcntl.LOCK_UN)
                    finally:
                        os.close(held[0])

    def _manifest(self, session_id: str, *, strict: bool = False) -> Dict[str, Any]:
        """``session.json``, or ``{}`` when missing. ``strict`` refuses another format version."""
        try:
            data = json.loads(safe_path(self.session_dir(session_id), "session.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        if isinstance(data, dict) and data.get("version") == FORMAT_VERSION:
            return data
        if strict:
            raise ValueError(f"unsupported session format: {session_id}")
        return {}

    def _update_manifest(self, session_id: str, **changes: Any) -> Dict[str, Any]:
        """Merge ``changes`` into ``session.json``, creating it on first write. Call while writing."""
        now = _now()
        manifest = self._manifest(session_id, strict=True) or {"version": FORMAT_VERSION, "session_id": session_id,
                                                 "client": self.client, "created_at": now}
        if not manifest.get("client") and self.client:
            manifest["client"] = self.client  # Recorded once; a later client never overwrites it.
        manifest.update(changes, updated_at=now)
        snapshot(safe_path(self.session_dir(session_id), "session.json"), manifest)
        return manifest

    @staticmethod
    async def _durable(function: Callable[..., Any], *args: Any) -> Any:
        """Run disk work in a thread; a cancelled caller still waits for the write to finish."""
        write = asyncio.create_task(asyncio.to_thread(function, *args))
        try:
            return await asyncio.shield(write)
        except asyncio.CancelledError:
            await write
            raise

    def transcript_message_count(self, session_id: str) -> int:
        """Count saved transcript messages without reading or hydrating the message log."""
        return int(self._manifest(session_id).get("message_count") or 0)

    def session_workspace(self, session_id: str) -> str:
        """Return the recorded workspace, or an empty string for older sessions."""
        value = self._manifest(session_id).get("workspace")
        return value if isinstance(value, str) else ""

    def remember_workspace(self, session_id: str, workspace: Path) -> None:
        """Record a workspace once without replacing an existing session's origin."""
        with self._writing(session_id):
            if not self.session_workspace(session_id):
                self._update_manifest(session_id, workspace=str(workspace.resolve()))

    # --- conversation -------------------------------------------------------------

    async def save_conversation(self, *, session_id: str, messages: List[Message]) -> None:
        await self._durable(self._save_conversation, session_id, list(messages))

    def _save_conversation(self, session_id: str, messages: List[Message]) -> None:
        """Append what is new. A shorter or re-summarized context is a compaction boundary."""
        with self._writing(session_id) as session:
            self._manifest(session_id, strict=True)
            incoming = archive([_payload(message) for message in messages], session.dir)
            stored = session.context()
            seq = session.messages.next_seq
            if incoming[: len(stored)] == stored or not self._is_compaction(stored, incoming):
                # In-place edits (tool stubs, injected memory) never mint a boundary.
                records = [{"seq": seq + i, "message": item} for i, item in enumerate(incoming[len(stored):])]
            else:
                rest = list(incoming)
                system = next((item for item in rest if item.get("role") == "system"), None)
                if system is not None:
                    rest.remove(system)
                summary = rest.pop(0) if rest else {"role": "user", "content": ""}
                boundary = {"through_seq": seq - 1, "summary": summary, "system": system, "created_at": _now()}
                records = [{"seq": seq, "compaction": boundary},
                           *({"seq": seq + i, "message": item} for i, item in enumerate(rest, 1))]
            if not records and session.messages.path.exists():
                return
            session.messages.append(records)
            transcript = session.transcript()
            title = next((text for item in transcript if item.get("role") == "user"
                          and (text := text_from_content(item.get("content")).strip())
                          and not text.startswith(COMPACTED_CONTEXT_MARK)), "")
            self._update_manifest(session_id, message_count=len(transcript), title=title)

    @staticmethod
    def _is_compaction(stored: List[Dict[str, Any]], incoming: List[Dict[str, Any]]) -> bool:
        if len(incoming) < len(stored):
            return True
        new_marks = [item for item in incoming if _is_compaction_summary(item)]
        old_marks = [item for item in stored if _is_compaction_summary(item)]
        return bool(new_marks) and (not old_marks or old_marks[-1] != new_marks[-1])

    def _messages(self, session_id: str, payloads: Callable[[_Session], List[Dict[str, Any]]]) -> List[Message]:
        with self._lock:
            session = self._session(session_id)
            return [Message.model_validate(hydrate(item, session.dir)) for item in payloads(session)]

    async def load_conversation(self, *, session_id: str) -> List[Message]:
        """The model context to resume with."""
        return await asyncio.to_thread(self._messages, session_id, _Session.context)

    async def load_transcript(self, *, session_id: str) -> List[Message]:
        """Every message, for history views; compaction never hides any."""
        return await asyncio.to_thread(self._messages, session_id, _Session.transcript)

    async def load_resume(self, *, session_id: str) -> tuple[List[Message], List[Message]]:
        return (await self.load_transcript(session_id=session_id),
                await self.load_conversation(session_id=session_id))

    async def load_compactions(self, session_id: str) -> List[Dict[str, Any]]:
        with self._lock:
            session = self._session(session_id)
            return [hydrate(item, session.dir) for item in session.compactions()]

    # --- checkpoints ---------------------------------------------------------------

    async def save_checkpoint(self, *, checkpoint: Checkpoint) -> None:
        payload = checkpoint.model_dump(exclude={"messages"})
        payload["metadata"] = {**self.checkpoint_metadata(), **payload["metadata"]}  # read on the event loop
        await self._durable(self._save_checkpoint, checkpoint.session_id, payload)

    def _save_checkpoint(self, session_id: str, payload: Dict[str, Any]) -> None:
        with self._writing(session_id) as session:
            if payload["status"] == "completed":  # A completed turn is a fork point.
                goal = payload["metadata"].get("goal") or ""
                session.messages.append([{"seq": session.messages.next_seq,
                                          "turn": {"turn": payload["turn"], "goal": goal}}])
            self._update_manifest(session_id, checkpoint=payload)

    async def load_checkpoint(self, *, session_id: str) -> Optional[Checkpoint]:
        saved = self._manifest(session_id).get("checkpoint")
        if not isinstance(saved, dict):
            return None
        messages = await self.load_conversation(session_id=session_id)
        return Checkpoint.model_validate({**saved, "session_id": session_id, "messages": messages})

    def checkpoint_goal(self, session_id: str) -> str:
        metadata = (self._manifest(session_id).get("checkpoint") or {}).get("metadata") or {}
        return str(metadata.get("goal") or "")

    # --- costs -------------------------------------------------------------------------

    def session_costs(self, session_id: str) -> dict[str, float]:
        try:
            costs = self._manifest(session_id).get("costs") or {}
        except ValueError:
            return {}
        return {str(model): float(amount) for model, amount in costs.items()
                if isinstance(amount, (int, float)) and amount >= 0}

    def record_message_cost(self, session_id: str, model_id: str, amount: float) -> dict[str, float]:
        """Add one response's USD cost; returns the per-model totals."""
        if not model_id or not isinstance(amount, (int, float)) or amount < 0:
            return self.session_costs(session_id)
        with self._writing(session_id):
            costs = self.session_costs(session_id)
            costs[model_id] = costs.get(model_id, 0.0) + float(amount)
            self._update_manifest(session_id, costs=costs)
            return costs

    # --- event journal -------------------------------------------------------------------

    async def append_event(self, *, event_type: str, payload: dict[str, Any]) -> None:
        if event_type in SKIP_EVENTS:
            return
        for name, body in self.fields.apply(event_type, payload) if self.fields else [(event_type, payload)]:
            await self._durable(self._append_event, name, body)

    def _append_event(self, event_type: str, payload: dict[str, Any]) -> None:
        session_id = str(payload.get("session_id") or "")
        if not session_id:
            return
        with self._writing(session_id) as session:
            session.events.read()
            key = event_key(payload)
            if key is not None and key in session.event_keys:
                return
            session.events.append([{"type": event_type, "payload": archive(dict(payload), session.dir)}])
            if not session.dir.joinpath("session.json").exists():
                self._update_manifest(session_id)
            if event_type == "usage":
                if not payload.get("parent_id"):
                    self.record_message_cost(session_id, str(payload.get("model_id") or ""),
                                             payload.get("session_cost"))  # type: ignore[arg-type]
                if self.stats_file is not None:
                    raw_tokens = payload.get("total_tokens")
                    raw_ts = payload.get("ts")
                    try:
                        record_usage(
                            self.stats_file,
                            tokens=int(raw_tokens) if isinstance(raw_tokens, (int, float)) else 0,
                            session_id="" if payload.get("parent_id") else session_id,
                            model_id=str(payload.get("model_id") or ""),
                            ts=raw_ts if isinstance(raw_ts, (int, float)) else None,
                            event_session_id=session_id,
                            event_key=key,
                            journal_path=session.events.path,
                            session_roots=self.stats_roots,
                        )
                    except (OSError, ValueError) as exc:
                        _LOGGER.warning("Failed to update stats file %s: %s", self.stats_file, exc)
            child = str(payload.get("child_session_id") or "")
            if event_type == "agent_spawned" and child:
                with self._writing(child):
                    self._update_manifest(child, parent_session_id=session_id)
            if event_type in TERMINAL_EVENT_TYPES:
                self._collect(session, key[0] if key else None, None)

    async def annotate_run_completed(self, *, session_id: str, run_id: str, completion_verb: str,
                                     duration: str = "", elapsed_seconds: float | None = None) -> None:
        """Journal the completed run's display fields (``run_completed_meta``)."""
        if not session_id or not run_id or not completion_verb:
            return
        payload: dict[str, Any] = {"session_id": session_id, "run_id": run_id, "completion_verb": completion_verb}
        if duration:
            payload["duration"] = duration
        if elapsed_seconds is not None:
            payload["elapsed_seconds"] = elapsed_seconds
        await self.append_event(event_type="run_completed_meta", payload=payload)

    async def collect_run_events(self, *, session_id: str, run_id: str | None = None,
                                 keys: List[EventKey] | None = None) -> list[EventKey]:
        """Mark a finished run's mid-run events collected (append-only overlays). Returns the new keys."""
        if not session_id:
            return []
        with self._writing(session_id) as session:
            session.events.read()
            return self._collect(session, run_id, keys)

    @staticmethod
    def _collect(session: _Session, run_id: str | None, keys: List[EventKey] | None) -> list[EventKey]:
        targets = keys if keys is not None else session.collectable.get(run_id or session.latest_terminal_run, [])
        pending = list(dict.fromkeys(key for key in targets if key not in session.collected))
        session.events.append([{"type": "collected", "payload": {
            "run_id": run_id_, "session_id": session.dir.name, "seq": seq, "collected": True}}
            for run_id_, seq in pending])
        return pending

    async def load_events(self, *, session_id: str) -> list[tuple[str, dict[str, Any]]]:
        return await asyncio.to_thread(self._load_events, session_id)

    def _load_events(self, session_id: str) -> list[tuple[str, dict[str, Any]]]:
        with self._lock:
            session = self._session(session_id)
            records, collected = list(session.events.read()), set(session.collected)
        events = []
        for record in records:
            kind, payload = str(record.get("type") or ""), record.get("payload")
            if kind == "collected" or not isinstance(payload, dict):
                continue
            payload = hydrate(payload, session.dir)
            if event_key(payload) in collected:
                payload["collected"] = True
            events.append((kind, payload))
        return events

    async def load_children(self, *, parent_session_id: str) -> list[dict[str, Any]]:
        """Subagents spawned in this session, in spawn order, with their final status."""
        children: Dict[str, dict[str, Any]] = {}
        for kind, payload in await self.load_events(session_id=parent_session_id):
            child_id = str(payload.get("child_id") or "")
            if kind == "agent_spawned" and child_id:
                children[child_id] = {**payload, "status": "running", "output_text": ""}
            elif kind in {"agent_completed", "agent_failed"} and child_id in children:
                status = "completed" if kind == "agent_completed" else (
                    "cancelled" if payload.get("error_type") == "HarnessCancelled" else "failed")
                children[child_id].update(status=status,
                                          output_text=str(payload.get("output_text") or payload.get("message") or ""))
        return list(children.values())

    # --- listing and forks ----------------------------------------------------------------

    async def list_sessions(self) -> List[SessionSummary]:
        return await asyncio.to_thread(self._list_sessions)

    def _list_sessions(self) -> List[SessionSummary]:
        """Top-level sessions, newest first. Reads only each ``session.json``."""
        rows = []
        for folder in self.root.iterdir():
            if folder.is_symlink() or not folder.is_dir() or not _SESSION_ID.fullmatch(folder.name):
                continue
            manifest = self._manifest(folder.name)
            if not manifest or manifest.get("parent_session_id"):
                continue
            rows.append(SessionSummary(
                session_id=folder.name, updated_at=str(manifest.get("updated_at") or ""),
                message_count=int(manifest.get("message_count") or 0),
                first_message=str(manifest.get("title") or ""), client=str(manifest.get("client") or "")))
        return sorted(rows, key=lambda row: row.updated_at, reverse=True)

    def _fork_source(self, session_id: str) -> _Session:
        if not safe_path(self.session_dir(session_id), "messages.jsonl").is_file():
            raise ValueError("session not found")
        if (self._manifest(session_id).get("client") or "") != self.client:
            raise ValueError("session not found")
        with self._lock:
            return self._session(session_id)

    async def list_fork_checkpoints(self, session_id: str) -> list[dict[str, int]]:
        points = await asyncio.to_thread(lambda: self._fork_source(session_id).fork_points())
        return [{"checkpoint_id": number, "message_count": count} for number, (_, count) in enumerate(points, 1)]

    async def fork_session(self, session_id: str, checkpoint_id: int | None = None) -> tuple[str, int]:
        """A new session holding this one's conversation through a completed turn."""
        if checkpoint_id is not None and (type(checkpoint_id) is not int or checkpoint_id < 1):
            raise ValueError("checkpoint_id must be a positive integer")
        return await self._durable(self._fork_session, session_id, checkpoint_id)

    def _fork_session(self, session_id: str, checkpoint_id: int | None) -> tuple[str, int]:
        source = self._fork_source(session_id)
        with self._lock:
            records, points = list(source.messages.read()), source.fork_points()
        selected = checkpoint_id if checkpoint_id is not None else len(points)
        if not 1 <= selected <= len(points):
            raise ValueError("completed checkpoint not found")
        new_id = str(uuid.uuid4())
        lineage = {"source_session_id": session_id, "checkpoint_id": selected}
        source_manifest = self._manifest(session_id)
        parent_id = source_manifest.get("parent_session_id")
        workspace = self.session_workspace(session_id) or (self.session_workspace(parent_id) if isinstance(parent_id, str) else "")
        prefix = records[: points[selected - 1][0] + 1]
        goal = prefix[-1]["turn"].get("goal") or ""
        with tempfile.TemporaryDirectory(prefix=".fork-", dir=self.root) as temporary:
            staged = Path(temporary) / "bundle"
            copied = [archive(hydrate(record, source.dir), staged) for record in prefix]
            publish(staged / "messages.jsonl", "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in copied).encode())
            now = _now()
            checkpoint = Checkpoint(session_id=new_id, turn=prefix[-1]["turn"]["turn"], status="completed",
                                    metadata={"goal": goal} if goal else {}).model_dump(exclude={"messages"})
            transcript = [record for record in copied if "message" in record]
            snapshot(staged / "session.json", {
                "version": FORMAT_VERSION, "session_id": new_id, "client": self.client, "created_at": now,
                "updated_at": now, "forked_from": lineage, "checkpoint": checkpoint,
                "message_count": len(transcript), "title": source_manifest.get("title", ""),
                "workspace": workspace})
            os.rename(staged, self.session_dir(new_id))  # Readers never see a partial fork.
            fsync_dir(self.root)
        return new_id, selected
