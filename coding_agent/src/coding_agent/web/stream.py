"""A held session's event stream: numbered events, the sink that publishes them, and the in-memory cursor.

The page follows ``SessionStream`` from a cursor. ``SessionSink`` is the
agent's sink: it applies widget fields, publishes every event, and hands
the run in progress a copy. The saved transcript covers events through
``cursor``; the live buffer serves only later ``<session>:<hold>:<n>`` ids.
That boundary lives in memory for this hold only. On restore the full
journal is history and numbering starts again from 1 under a new hold.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator
from typing import Any

from coding_agent.addons.persistence.jsonl import SKIP_EVENTS
from coding_agent.tools.event_fields import EventFields
from core_harness import ControlPlaneEvent, EventSink, HumanInteraction

UNSAVED = SKIP_EVENTS


class StreamGone(LookupError):
    pass


class SessionStream:

    def __init__(self, session_id: str = "") -> None:
        self.session_id = session_id
        self.hold = uuid.uuid4().hex
        self.events: list[ControlPlaneEvent] = []
        self.first = 1
        self._keep = 1
        self.closed = False
        self._wake = asyncio.Event()

    @property
    def last(self) -> int:
        return self.first + len(self.events) - 1

    def event_id(self, n: int) -> str:
        return f"{self.session_id}:{self.hold}:{n}"

    def publish(self, event_type: str, payload: dict[str, Any]) -> None:
        self.events.append(ControlPlaneEvent.typed(event_type, payload))
        self.trim(self._keep - 1)
        self._wake.set()
        self._wake = asyncio.Event()

    def keep_after(self, through: int) -> None:
        self._keep = max(self._keep, through + 1)

    def trim(self, through: int) -> None:
        self.keep_after(through)
        drop = min(max(through - self.first + 1, 0), len(self.events))
        del self.events[:drop]
        self.first += drop

    def close(self) -> None:
        self.closed = True
        self._wake.set()

    def read(self, after: int) -> AsyncIterator[tuple[int, ControlPlaneEvent]]:
        if not self.first - 1 <= after <= self.last:
            raise StreamGone(after)
        return self._follow(after)

    async def _follow(self, after: int) -> AsyncIterator[tuple[int, ControlPlaneEvent]]:
        while True:
            wake = self._wake
            while after < self.last:
                if after < self.first - 1:
                    return
                after += 1
                yield after, self.events[after - self.first]
            if after < self.first - 1 or self.closed:
                return
            await wake.wait()


def parse_cursor(value: str, stream: SessionStream) -> int:
    parts = value.split(":")
    if len(parts) != 3:
        raise StreamGone(value)
    session, hold, ordinal = parts
    if session != stream.session_id or hold != stream.hold:
        raise StreamGone(value)
    if not ordinal.isascii() or not ordinal.isdigit():
        raise StreamGone(value)
    return int(ordinal)


class SessionSink(EventSink):

    def __init__(self, session_id: str = "") -> None:
        super().__init__()
        self.session_id = session_id
        self.interaction = HumanInteraction(self)
        self.fields = EventFields()
        self.stream = SessionStream(session_id)
        self.run: EventSink | None = None
        self.cursor = 0
        self.saved = 0
        self._lock = asyncio.Lock()

    def commit(self) -> None:
        self.cursor = self.stream.last

    async def end_run(self, run_id: str, status: str, error: object) -> None:
        async with self._lock:
            self.stream.publish("done", {"run_id": run_id, "status": status, "error": error})
            self.stream.keep_after(self.stream.last)
            self.commit()

    async def deliver(self, event_type: str, payload: dict[str, Any]) -> None:
        async with self._lock:
            target = self.run
            for name, body in self.fields.apply(event_type, payload):
                self.stream.publish(name, body)
                if name not in UNSAVED and body.get("session_id") == self.session_id:
                    self.saved += 1
                if target is not None:
                    await target.deliver(name, body)
            self.commit()


__all__ = [
    "SessionSink",
    "SessionStream",
    "StreamGone",
    "UNSAVED",
    "parse_cursor",
]
