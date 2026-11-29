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

from core_harness import ControlPlaneEvent, EventSink, HumanInteraction

from coding_agent.addons.persistence.jsonl import SKIP_EVENTS
from coding_agent.widget_fields import EventFields

# Mid-token deltas the journal does not keep.
UNSAVED = SKIP_EVENTS


class StreamGone(LookupError):
    """A session stream no longer holds the events after the cursor asked for."""


class StreamCursor(int):
    """An event number in one hold of a session stream."""

    def __new__(cls, n: int, hold: str) -> StreamCursor:
        cursor = int.__new__(cls, n)
        cursor.hold = hold
        return cursor

    def __add__(self, other: object) -> StreamCursor:
        if isinstance(other, int):
            return StreamCursor(int(self) + int(other), self.hold)
        return NotImplemented

    def __radd__(self, other: object) -> StreamCursor:
        return self.__add__(other)


class SessionStream:
    """A session's events, numbered from 1, kept from the start of its latest run.

    The page reads it from a cursor and gets every later event as it arrives.
    Events before the retained start are dropped on the next publish, or at
    once when a new run starts: the session's saved history holds them.
    Each hold of a session has its own marker, so a cursor from a previous
    hold is rejected even when the new stream has reached the same numbers.
    """

    def __init__(self, session_id: str = "", hold: str | None = None) -> None:
        self.session_id = session_id
        self.hold = hold if hold is not None else uuid.uuid4().hex
        self.events: list[ControlPlaneEvent] = []
        # The number of the first event in ``events``.
        self.first = 1
        # The first event number to keep; publish drops everything before it.
        self._keep = 1
        self.closed = False
        self._wake = asyncio.Event()

    @property
    def last(self) -> StreamCursor:
        """The number of the newest event; 0 before the first."""
        return StreamCursor(self.first + len(self.events) - 1, self.hold)

    def event_id(self, n: int) -> str:
        """The SSE id ``<session>:<hold>:<n>`` for a position in this hold."""
        return f"{self.session_id}:{self.hold}:{n}"

    def publish(self, event_type: str, payload: dict[str, Any]) -> None:
        """Append one numbered event and drop anything before the retained start."""
        self.events.append(ControlPlaneEvent.typed(event_type, payload))
        self.trim(self._keep - 1)
        self._wake.set()
        self._wake = asyncio.Event()

    def keep_after(self, through: int) -> None:
        """Drop events through ``through`` on the next publish, not before."""
        self._keep = max(self._keep, through + 1)

    def trim(self, through: int) -> None:
        """Drop the events numbered up to ``through``, and keep doing so on later publishes."""
        self.keep_after(through)
        drop = min(max(through - self.first + 1, 0), len(self.events))
        del self.events[:drop]
        self.first += drop

    def close(self) -> None:
        """End every reader once it has what was published."""
        self.closed = True
        self._wake.set()

    def read(self, after: int | str) -> AsyncIterator[tuple[int, ControlPlaneEvent]]:
        """Every event after ``after``, then each new one, until the stream closes.

        ``after`` is a number in this hold, a ``StreamCursor`` from a hold, or
        an SSE id ``<session>:<hold>:<n>``. ``StreamGone`` at once when it
        names another hold or is not a cursor this stream can continue from;
        a reader that later falls behind a trim simply ends.
        """
        n = parse_cursor(after, self)
        if not self.first - 1 <= n <= self.last:
            raise StreamGone(after)
        return self._follow(n)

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


def parse_cursor(value: object, stream: SessionStream) -> int:
    """The event number to follow after in ``stream``.

    A bare number is a position in this hold. A ``StreamCursor`` or an SSE id
    ``<session>:<hold>:<n>`` must name this stream's hold; any other hold is
    ``StreamGone``.
    """
    if value is None or value == "":
        return 0
    if isinstance(value, StreamCursor):
        if value.hold != stream.hold:
            raise StreamGone(value)
        return int(value)
    if isinstance(value, int):
        return int(value)
    text = str(value).strip()
    if text.isdigit():
        return int(text)
    parts = text.split(":")
    if len(parts) != 3:
        raise StreamGone(value)
    session, hold, ordinal = parts
    if session != stream.session_id or hold != stream.hold:
        raise StreamGone(value)
    try:
        return max(int(ordinal), 0)
    except ValueError:
        raise StreamGone(value) from None


class SessionSink(EventSink):
    """One agent's sink: the widget fields on every event, to the session stream and the run in progress.

    Questions wait for a person (``HumanInteraction``), who answers through
    ``CodingAgentBackend.answer``. ``cursor`` and ``saved`` are the in-memory
    boundary for this hold: the first ``saved`` journal events of this
    session cover the stream through ``cursor``. Child events that share this
    sink but journal under another ``session_id`` are published, not counted.
    The boundary is not written to disk. On a new hold, ``saved`` is the
    journal's current length and ``cursor`` is 0.
    """

    def __init__(self, session_id: str = "") -> None:
        super().__init__()
        self.session_id = session_id
        self.interaction = HumanInteraction(self)
        self.fields = EventFields()
        self.stream = SessionStream(session_id)
        self.run: EventSink | None = None
        self.cursor: int = StreamCursor(0, self.stream.hold)
        self.saved = 0
        self._lock = asyncio.Lock()

    def commit(self) -> None:
        """Set the cursor to the current stream end; the saved count is unchanged."""
        self.cursor = self.stream.last

    async def end_run(self, run_id: str, status: str, error: object) -> None:
        """Publish the run's ``done`` and move the cursor past it."""
        async with self._lock:
            self.stream.publish("done", {"run_id": run_id, "status": status, "error": error})
            # The saved history has this run; drop it on the next publish, not now,
            # so a view can still tell an unpublished tail from a trimmed run.
            self.stream.keep_after(self.stream.last)
            self.commit()

    async def deliver(self, event_type: str, payload: dict[str, Any]) -> None:
        """Apply widget fields, publish each event to the session stream and the run, and advance the cursor.

        A journaled event of this session also counts toward ``saved``; a
        mid-token delta, or an event whose ``session_id`` is not this
        session's, does not. The journal is not read or written here.
        Concurrent delivers are applied one after another so the numbers stay
        in order.
        """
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
    "StreamCursor",
    "StreamGone",
    "UNSAVED",
    "parse_cursor",
]
