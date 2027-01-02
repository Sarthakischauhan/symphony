from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any, Literal, Self

from pydantic import BaseModel, Field, JsonValue

from coding_agent.addons.persistence.active import SessionLease, claim_session
from coding_agent.addons.persistence.files import publish, safe_path
from coding_agent.addons.persistence.protocol import as_local_store

if TYPE_CHECKING:
    from coding_agent.agent import CodingAgent


class WorkflowPaused(Exception):
    def __init__(self, name: str):
        self.name = name
        super().__init__(f"Waiting for input at {name!r}")


class StepInterrupted(RuntimeError):
    def __init__(self, name: str):
        self.name = name
        super().__init__(f"Check effects of {name!r} before restarting with retry={name!r}")


class _Entry(BaseModel):
    name: str
    kind: Literal["prompt", "step", "wait"]
    digest: str
    status: Literal["started", "completed", "waiting"]
    output: JsonValue = None


class _Journal(BaseModel):
    workspace: str
    session_id: str
    entries: list[_Entry] = Field(default_factory=list)


class Workflow:
    def __init__(self, agent: CodingAgent, *, retry: str | None = None):
        store = as_local_store(agent.persistence)
        if store is None:
            raise TypeError("Workflow requires local JSONL persistence")
        self.agent = agent
        self.retry = retry
        self._path = safe_path(store.session_dir(agent.session_id), "workflow.json")
        self._lease: SessionLease | None = None
        self._owner: asyncio.Task[Any] | None = None
        self._session_id = agent.session_id
        self._journal = _Journal(workspace=str(agent.workspace), session_id=self._session_id)
        self._cursor = 0
        self._running = False

    def __enter__(self) -> Self:
        if self._lease is not None:
            raise RuntimeError("Workflow already active")
        if self.agent.session_id != self._session_id:
            raise RuntimeError("Agent session changed")
        owner = asyncio.current_task()
        lease = claim_session(self.agent.session_id, workspace=self.agent.workspace, kind="workflow")
        try:
            if self._path.exists():
                saved = _Journal.model_validate_json(self._path.read_bytes())
                if saved.workspace != str(self.agent.workspace) or saved.session_id != self.agent.session_id:
                    raise ValueError("Workflow belongs to a different workspace or session")
                self._journal = saved
            else:
                self._journal = _Journal(workspace=str(self.agent.workspace), session_id=self._session_id)
            self._owner = owner
            self._cursor = 0
            self._lease = lease
            return self
        except BaseException:
            lease.release()
            raise

    def __exit__(self, *exc: Any) -> None:
        if self._lease is not None:
            self._lease.release()
            self._lease = None
            self._owner = None

    async def prompt(self, name: str, text: str) -> str:
        async def generate() -> str:
            return (await self.agent.run(text)).output_text

        result = await self._execute(name, "prompt", [text], generate)
        if not isinstance(result, str):
            raise ValueError("Invalid saved prompt output")
        return result

    async def step(self, name: str, action: Callable[..., Awaitable[JsonValue]], *args: JsonValue) -> JsonValue:
        return await self._execute(name, "step", list(args), lambda: action(*args))

    def wait(self, name: str, value: str | None = None) -> str:
        if value is not None and not isinstance(value, str):
            raise TypeError("Workflow input must be a string")
        entry = self._entry(name, "wait", [])
        if entry.status == "waiting":
            if value is None:
                raise WorkflowPaused(name)
            entry = self._complete(entry, value)
        else:
            self._cursor += 1
        if not isinstance(entry.output, str):
            raise ValueError("Invalid saved input")
        return entry.output

    async def _execute(
        self,
        name: str,
        kind: Literal["prompt", "step"],
        inputs: list[JsonValue],
        invoke: Callable[[], Awaitable[JsonValue]],
    ) -> JsonValue:
        replay = self._cursor < len(self._journal.entries)
        entry = self._entry(name, kind, inputs)
        if entry.status == "completed":
            self._cursor += 1
        else:
            if replay and self.retry != name:
                raise StepInterrupted(name)
            self.retry = None
            self._running = True
            try:
                entry = self._complete(entry, await invoke())
            finally:
                self._running = False
        return json.loads(json.dumps(entry.output))

    def _entry(self, name: str, kind: Literal["prompt", "step", "wait"], inputs: list[JsonValue]) -> _Entry:
        if self._lease is None or self._owner is not asyncio.current_task() or self._running:
            raise RuntimeError("Use workflow steps sequentially inside the owning context")
        if self.agent.session_id != self._session_id:
            raise RuntimeError("Agent session changed")
        if not name.strip():
            raise ValueError("Step name cannot be empty")
        digest = hashlib.sha256(json.dumps(inputs, sort_keys=True, allow_nan=False).encode()).hexdigest()
        entries = self._journal.entries
        if self._cursor < len(entries):
            entry = entries[self._cursor]
            if (entry.name, entry.kind, entry.digest) != (name, kind, digest):
                raise ValueError(f"Workflow changed at {entry.name!r}. Start a new session.")
            return entry
        if any(entry.name == name for entry in entries):
            raise ValueError(f"Duplicate workflow step {name!r}")
        entry = _Entry(name=name, kind=kind, digest=digest, status="waiting" if kind == "wait" else "started")
        self._save([*entries, entry])
        return entry

    def _complete(self, entry: _Entry, output: JsonValue) -> _Entry:
        completed = _Entry.model_validate({**entry.model_dump(), "status": "completed", "output": output})
        json.dumps(completed.output, allow_nan=False)
        entries = self._journal.entries.copy()
        entries[self._cursor] = completed
        self._save(entries)
        self._cursor += 1
        return completed

    def _save(self, entries: list[_Entry]) -> None:
        updated = self._journal.model_copy(update={"entries": entries})
        publish(self._path, updated.model_dump_json().encode())
        self._journal = updated
