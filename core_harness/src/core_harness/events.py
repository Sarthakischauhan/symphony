from __future__ import annotations

import asyncio
import logging
import time
import uuid
from enum import Enum
from typing import Any, Awaitable, Callable, Dict, List, Mapping, Optional, Protocol, Sequence, Union

from pydantic import BaseModel, Field

logger = logging.getLogger(__name__)

TERMINAL_RUN_EVENTS = frozenset({"run_completed", "run_cancelled", "run_limit_exceeded", "run_failed"})

Emit = Callable[[str, Dict[str, Any]], Awaitable[None]]
Listener = Callable[[str, Dict[str, Any]], None]


class ControlPlaneEventType(str, Enum):
    RUN_STARTED = "run_started"
    RUN_COMPLETED = "run_completed"
    RUN_FAILED = "run_failed"
    RUN_CANCELLED = "run_cancelled"
    RUN_LIMIT_EXCEEDED = "run_limit_exceeded"
    TURN_STARTED = "turn_started"
    TURN_COMPLETED = "turn_completed"
    RESPONSE_INTERRUPTED = "response_interrupted"
    TEXT_DELTA = "text_delta"
    REASONING_DELTA = "reasoning_delta"
    MODEL_RETRY_SCHEDULED = "model_retry_scheduled"
    TOOL_CALL_STARTED = "tool_call_started"
    TOOL_CALL_DELTA = "tool_call_delta"
    TOOL_CALL_ARGUMENTS = "tool_call_arguments"
    TOOL_EXECUTION_STARTED = "tool_execution_started"
    TOOL_EXECUTION_COMPLETED = "tool_execution_completed"
    USAGE = "usage"
    CONTEXT = "context"
    CONTEXT_WARNING = "context_warning"
    CONTEXT_IMAGE_PROJECTION = "context_image_projection"
    COMPACTION_STARTED = "compaction_started"
    COMPACTION_COMPLETED = "compaction_completed"
    MESSAGE_INJECTED = "message_injected"
    RUN_SUMMARY = "run_summary"
    RUN_PHASE = "run_phase"
    ASSISTANT_MESSAGE_STARTED = "assistant_message_started"
    ASSISTANT_MESSAGE_COMPLETED = "assistant_message_completed"
    REASONING_COMPLETED = "reasoning_completed"
    TOOL_EXECUTION_FAILED = "tool_execution_failed"
    TOOL_DENIED = "tool_denied"
    USER_INPUT_REQUESTED = "user_input_requested"
    USER_INPUT_RECEIVED = "user_input_received"
    QUESTION_ASKED = "question_asked"
    RUN_PROGRESS = "run_progress"
    RUN_METRICS = "run_metrics"
    CONFIG_CHANGED = "config_changed"
    CHILD_PROGRESS = "child_progress"
    AGENT_SPAWNED = "agent_spawned"
    AGENT_COMPLETED = "agent_completed"
    AGENT_FAILED = "agent_failed"
    WAITING_FOR_CHILDREN = "waiting_for_children"
    INBOX_ITEM_RECEIVED = "inbox_item_received"
    INBOX_WAKE_SUPPRESSED = "inbox_wake_suppressed"
    INBOX_FAILED = "inbox_failed"
    PLUGIN_EVENT = "plugin_event"
    MCP_STATUS = "mcp_status"


class ControlPlaneEvent(BaseModel):
    event_type: str
    payload: Dict[str, Any] = Field(default_factory=dict)

    @classmethod
    def typed(cls, event_type: Union[ControlPlaneEventType, str],
              payload: Optional[Dict[str, Any]] = None) -> "ControlPlaneEvent":
        return cls(event_type=event_name(event_type), payload=payload or {})


class InteractionPort:
    def __init__(self) -> None:
        self.pending: Dict[str, asyncio.Future[str]] = {}

    def expect(self, request_id: str) -> asyncio.Future[str]:
        if request_id not in self.pending:
            self.pending[request_id] = asyncio.get_running_loop().create_future()
        return self.pending[request_id]

    def answer(self, request_id: str, value: str = "") -> bool:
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
    def __init__(self, interaction: Optional[InteractionPort] = None, *, max_events: Optional[int] = None) -> None:
        self.events: List[ControlPlaneEvent] = []
        self.interaction = interaction or InteractionPort()
        self.max_events = max_events
        self._listeners: List[Listener] = []

    async def emit(self, event_type: Union[str, ControlPlaneEventType],
                   payload: Optional[Dict[str, Any]] = None) -> None:
        name, body = event_name(event_type), payload or {}
        await self.deliver(name, body)
        self.notify(name, body)

    async def deliver(self, event_type: str, payload: Dict[str, Any]) -> None:
        if self.max_events == 0:
            return
        self.events.append(ControlPlaneEvent.typed(event_type, payload))
        if self.max_events is not None and len(self.events) > self.max_events:
            del self.events[: len(self.events) - self.max_events]

    def subscribe(self, listener: Listener) -> Callable[[], None]:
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


class EventLog(Protocol):
    async def append_event(self, *, event_type: str, payload: Dict[str, Any]) -> None: ...


def event_name(event_type: Union[str, ControlPlaneEventType]) -> str:
    return event_type.value if isinstance(event_type, ControlPlaneEventType) else event_type


def normalize_event_type(event_type: Union[str, ControlPlaneEventType]) -> str:
    return event_name(event_type)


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
    ms = duration_ms(started_mono, ended_mono)
    out = {"ended_at": time.time(), "duration_ms": ms, **(payload or {})}
    if include_human:
        out.setdefault("duration_human", duration_human(ms))
    out.setdefault("elapsed_seconds", out["duration_ms"] / 1000.0)
    return out
