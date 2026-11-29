"""A held session's event stream: numbered events, the sink that publishes them, and the in-memory cursor.

The page follows ``SessionStream`` from a cursor. ``SessionSink`` is the
agent's sink: it applies widget fields, publishes every event, and hands
the run in progress a copy. The saved transcript covers events through
``cursor``; the live buffer serves only later ``<session>:<n>`` ids. That
boundary lives in memory for this hold only. On restore the full journal
is history and numbering starts again from 1.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from typing import Any

from core_harness import ControlPlaneEvent, EventSink, HumanInteraction

from coding_agent.widget_fields import EventFields

# Mid-token deltas the journal does not keep (JsonlPersistence._SKIP_EVENTS).
UNSAVED = frozenset({"text_delta", "reasoning_delta", "tool_call_delta"})


class StreamGone(LookupError):
    """A session stream no longer holds the events after the cursor asked for."""


class SessionStream:
    """A session's events, numbered from 1, kept from the start of its latest run.

    The page reads it from a cursor and gets every later event as it arrives.
    Events before the retained start are dropped on the next publish, or at
    once when a new run starts: the session's saved history holds them.
    """

    def __init__(self) -> None:
        self.events: list[ControlPlaneEvent] = []
        # The number of the first event in ``events``.
        self.first = 1
        # The first event number to keep; publish drops everything before it.
        self._keep = 1
        self.closed = False
        self._wake = asyncio.Event()

    @property
    def last(self) -> int:
        """The number of the newest event; 0 before the first."""
        return self.first + len(self.events) - 1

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

    def read(self, after: int) -> AsyncIterator[tuple[int, ControlPlaneEvent]]:
        """Every event after number ``after``, then each new one, until the stream closes.

        ``StreamGone`` at once when ``after`` is not a cursor this stream can
        continue from; a reader that later falls behind a trim simply ends.
        """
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


class SessionSink(EventSink):
    """One agent's sink: the widget fields on every event, to the session stream and the run in progress.

    Questions wait for a person (``HumanInteraction``), who answers through
    ``CodingAgentBackend.answer``. ``cursor`` and ``saved`` are the in-memory
    boundary for this hold: the first ``saved`` journal events cover the
    stream through ``cursor``. They are not written to disk. On a new hold,
    ``saved`` is the journal's current length and ``cursor`` is 0.
    """

    def __init__(self) -> None:
        super().__init__()
        self.interaction = HumanInteraction(self)
        self.fields = EventFields()
        self.stream = SessionStream()
        self.run: EventSink | None = None
        self.cursor = 0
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

        A journaled event also counts toward ``saved``; a mid-token delta does
        not. The journal is not read or written here. Concurrent delivers are
        applied one after another so the numbers stay in order.
        """
        async with self._lock:
            target = self.run
            for name, body in self.fields.apply(event_type, payload):
                self.stream.publish(name, body)
                if name not in UNSAVED:
                    self.saved += 1
                if target is not None:
                    await target.deliver(name, body)
            self.commit()


__all__ = ["SessionSink", "SessionStream", "StreamGone", "UNSAVED"]
