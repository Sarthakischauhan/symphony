"""An MCP manager and connection that hand a session the event batches a test pushes."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any, AsyncIterator, Optional

from core_harness.mcp_client.events import Batch, EventType, Occurrence


def occurrence(event_id: str, name: str = "issue.created", **data: Any) -> Occurrence:
    return Occurrence(event_id=event_id, name=name, timestamp="2026-12-29T10:00:00Z", data=data)


def event_type(name: str, *, delivery: tuple[str, ...] = ("push",), **schema: Any) -> EventType:
    return EventType(name=name, title="", description=f"Sent for {name}.", delivery=delivery,
                     input_schema=schema, payload_schema={})


class FakeEventServer:

    def __init__(self, name: str = "github", *, types: tuple[EventType, ...] = (), state: str = "connected") -> None:
        self.name = name
        self.types = list(types)
        self.status = SimpleNamespace(state=state, error="")
        self.supports_events = True
        self.watches: list[tuple[str, dict[str, Any], Optional[str]]] = []
        self.open = 0
        self.greeting: Batch | Exception = Batch()
        self._queues: list[tuple[str, asyncio.Queue[Batch | Exception]]] = []

    async def event_types(self, refresh: bool = False) -> list[EventType]:
        return self.types

    async def watch(self, name: str, arguments: Any = None, cursor: Optional[str] = None,
                    *, max_age_ms: Optional[int] = None) -> AsyncIterator[Batch]:
        self.watches.append((name, dict(arguments or {}), cursor))
        queue: asyncio.Queue[Batch | Exception] = asyncio.Queue()
        entry = (name, queue)
        self._queues.append(entry)
        self.open += 1
        try:
            if isinstance(self.greeting, Exception):
                raise self.greeting
            yield Batch(cursor=cursor) if self.greeting == Batch() else self.greeting
            while True:
                batch = await queue.get()
                if isinstance(batch, Exception):
                    raise batch
                yield batch
        finally:
            self.open -= 1
            self._queues.remove(entry)

    def push(self, batch: Batch | Exception, event: str = "") -> None:
        for name, queue in self._queues:
            if event in {"", name}:
                queue.put_nowait(batch)


class FakeEventManager:

    def __init__(self, *servers: FakeEventServer) -> None:
        self.servers = {server.name: server for server in servers}

    def get(self, name: str) -> Optional[FakeEventServer]:
        return self.servers.get(name)

    def names(self) -> list[str]:
        return list(self.servers)

    async def ready(self, name: str) -> FakeEventServer:
        await asyncio.sleep(0)
        return self.servers[name]

    def start(self) -> None:
        return None

    def summaries(self) -> list[dict[str, Any]]:
        return []

    async def aclose(self) -> None:
        return None
