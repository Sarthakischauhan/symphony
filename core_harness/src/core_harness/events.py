"""Outbound events (``EventSink``), questions for a human, and duration stamps.

Events go out through a sink; operations come in through ``CoreHarness.submit``.
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from typing import Any, Awaitable, Callable, Dict, List, Mapping, Optional, Protocol, Sequence, Union

from core_harness.types import ControlPlaneEvent, ControlPlaneEventType, event_name

logger = logging.getLogger(__name__)

Emit = Callable[[str, Dict[str, Any]], Awaitable[None]]
Listener = Callable[[str, Dict[str, Any]], None]
normalize_event_type = event_name

TERMINAL_RUN_EVENTS = frozenset({"run_completed", "run_cancelled", "run_limit_exceeded", "run_failed"})


class InteractionPort:
    """Answers questions a run puts to a human. The default has no human and returns ``default``.

    A sink has exactly one port. ``CoreHarness.submit(Answer(...))`` resolves a
    pending question through ``answer``.
    """

    def __init__(self) -> None:
        self.pending: Dict[str, asyncio.Future[str]] = {}

    def expect(self, request_id: str) -> asyncio.Future[str]:
        if request_id not in self.pending:
            self.pending[request_id] = asyncio.get_running_loop().create_future()
        return self.pending[request_id]

    def answer(self, request_id: str, value: str = "") -> bool:
        """Resolve one question. False when nothing was waiting on it."""
        future = self.pending.get(request_id)
        if future is None or future.done():
            return False
        future.set_result(value)
        return True

    def dismiss(self, value: str = "") -> None:
        for future in list(self.pending.values()):
            if not future.done():
                future.set_result(value)

    async def request_user_input(self, *, question: str, choices: Sequence[str] = (), default: str = "",
                                 kind: str = "question", metadata: Optional[Dict[str, Any]] = None,
                                 emit: Optional[Emit] = None) -> str:
        return default


class HumanInteraction(InteractionPort):
    """Publish ``question_asked`` on the sink and wait for the matching ``Answer``.

    One question is open at a time. ``fork`` gives a child sink a port that
    publishes on the child and is answered through the parent.
    """

    def __init__(self, sink: "EventSink") -> None:
        super().__init__()
        self.sink = sink
        self._lock = asyncio.Lock()

    def fork(self, sink: "EventSink") -> "HumanInteraction":
        child = type(self)(sink)
        child._lock, child.pending = self._lock, self.pending
        return child

    async def request_user_input(self, *, question: str, choices: Sequence[str] = (), default: str = "",
                                 kind: str = "question", metadata: Optional[Dict[str, Any]] = None,
                                 emit: Optional[Emit] = None) -> str:
        async with self._lock:
            request_id = uuid.uuid4().hex
            future = self.expect(request_id)
            try:
                await (emit or self.sink.emit)(ControlPlaneEventType.QUESTION_ASKED.value, {
                    "request_id": request_id, "question": question, "choices": list(choices),
                    "default": default, "kind": kind, **(metadata or {}),
                })
                return await future
            finally:
                self.pending.pop(request_id, None)


class EventSink:
    """In-memory event log. Override ``deliver`` to stream events (TUI, SSE).

    ``emit`` calls ``deliver`` and then every ``subscribe`` listener.
    """

    def __init__(self, interaction: Optional[InteractionPort] = None) -> None:
        self.events: List[ControlPlaneEvent] = []
        self.interaction = interaction or InteractionPort()
        self._listeners: List[Listener] = []

    async def emit(self, event_type: Union[str, ControlPlaneEventType],
                   payload: Optional[Dict[str, Any]] = None) -> None:
        name, body = event_name(event_type), payload or {}
        await self.deliver(name, body)
        self.notify(name, body)

    async def deliver(self, event_type: str, payload: Dict[str, Any]) -> None:
        self.events.append(ControlPlaneEvent.typed(event_type, payload))

    def subscribe(self, listener: Listener) -> Callable[[], None]:
        """Add a read-only listener that runs inline and must return at once. Returns an unsubscribe."""
        self._listeners.append(listener)

        def unsubscribe() -> None:
            if listener in self._listeners:
                self._listeners.remove(listener)

        return unsubscribe

    def notify(self, event_type: str, payload: Dict[str, Any]) -> None:
        for listener in tuple(self._listeners):
            try:
                listener(event_type, payload)
            except Exception:
                logger.exception("event listener failed on %s", event_type)


class IdentitySink(EventSink):
    """A sink handed to tools: it adds the emitting agent's ``agent_id`` and ``parent_id`` to what a
    tool emits itself, so a subagent's tool events can be told from its parent's.

    Delivery, the log, the listeners and the interaction port are the wrapped sink's.
    """

    def __init__(self, sink: EventSink, identity: Dict[str, Any]) -> None:
        self.wrapped = sink
        self.identity = identity
        self.interaction = sink.interaction
        self.events = sink.events
        self._listeners = sink._listeners

    async def emit(self, event_type: Union[str, ControlPlaneEventType],
                   payload: Optional[Dict[str, Any]] = None) -> None:
        await self.wrapped.emit(event_type, {**self.identity, **(payload or {})})

    def __getattr__(self, name: str) -> Any:
        return getattr(self.wrapped, name)


class EventLog(Protocol):
    async def append_event(self, *, event_type: str, payload: Dict[str, Any]) -> None: ...


# --- duration stamps --------------------------------------------------------------


def duration_ms(started_mono: float, ended_mono: Optional[float] = None) -> int:
    return max(0, round(((time.monotonic() if ended_mono is None else ended_mono) - started_mono) * 1000))


def duration_human(ms: int) -> str:
    if 0 < ms < 1000:
        return f"{ms}ms"
    hours, rest = divmod(max(0, ms // 1000), 3600)
    minutes, seconds = divmod(rest, 60)
    return f"{hours}h {minutes}m {seconds}s" if hours else f"{minutes}m {seconds}s" if minutes else f"{seconds}s"


def with_started(payload: Optional[Mapping[str, Any]] = None, *, at: Optional[float] = None) -> Dict[str, Any]:
    return {"started_at": time.time() if at is None else float(at), **(payload or {})}


def with_ended(payload: Optional[Mapping[str, Any]], started_mono: float, *,
               ended_mono: Optional[float] = None, include_human: bool = True) -> Dict[str, Any]:
    """Add ``ended_at``, ``duration_ms`` (+ ``duration_human``, ``elapsed_seconds``) unless present."""
    ms = duration_ms(started_mono, ended_mono)
    out = {"ended_at": time.time(), "duration_ms": ms, **(payload or {})}
    if include_human:
        out.setdefault("duration_human", duration_human(ms))
    out.setdefault("elapsed_seconds", out["duration_ms"] / 1000.0)
    return out
