"""MCP Events (``io.modelcontextprotocol/events``): an MCP server reports what happens in an upstream system.

``EventChannel`` belongs to one ``McpConnection``. ``watch`` follows one event
type, over a push stream (``events/stream``) where the server offers it and by
polling (``events/poll``) otherwise. It never holds state that matters: the
caller stores the cursor of each ``Batch`` after handling its events and passes
it back after a restart. Delivery is at least once, so the caller drops
repeated ``event_id`` values.

``StreamTap`` sits between the transport and the SDK session. Notifications of
all push streams share one wire, and the SDK hands notifications on without a
promise about their order, so the tap routes them in arrival order. It also
adds the ``Mcp-Param-*`` headers an event type asks for.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import random
import time
from collections.abc import AsyncIterator, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Dict, List, Optional

if TYPE_CHECKING:
    from core_harness.mcp_client.manager import McpConnection

logger = logging.getLogger(__name__)

EVENTS_EXTENSION = "io.modelcontextprotocol/events"
SUBSCRIPTION_ID = "io.modelcontextprotocol/subscriptionId"
PREFIX = "notifications/events/"
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
NOT_FOUND = -32023
FORBIDDEN = -32024
UNSUPPORTED = -32026
POLL_FLOOR_SECONDS = 1.0
POLL_DEFAULT_SECONDS = 15.0
POLL_CEILING_SECONDS = 600.0
HEARTBEAT_SECONDS = 30.0
RETRY_SECONDS = (1.0, 60.0)
CONFIRM_SECONDS = 30.0
REQUEST_SECONDS = 60.0
CATALOG_SECONDS = 60.0
MAX_PAGES = 100


class EventsUnsupported(Exception):
    pass


class SubscriptionEnded(Exception):
    pass


@dataclass(frozen=True)
class EventType:
    name: str
    title: str = ""
    description: str = ""
    delivery: tuple[str, ...] = ()
    input_schema: Dict[str, Any] = field(default_factory=dict)
    payload_schema: Dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_wire(cls, raw: Any) -> Optional["EventType"]:
        if not isinstance(raw, Mapping) or not isinstance(raw.get("name"), str) or not raw["name"]:
            return None
        delivery = raw.get("delivery")
        return cls(
            name=raw["name"],
            title=_text(raw.get("title")),
            description=_text(raw.get("description")).strip(),
            delivery=tuple(mode for mode in delivery if isinstance(mode, str)) if isinstance(delivery, list) else (),
            input_schema=_mapping(raw.get("inputSchema")),
            payload_schema=_mapping(raw.get("payloadSchema")),
        )

    def summary(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "title": self.title,
            "description": self.description,
            "delivery": list(self.delivery),
            "input_schema": self.input_schema,
            "payload_schema": self.payload_schema,
        }


@dataclass(frozen=True)
class Occurrence:
    event_id: str
    name: str
    timestamp: str
    data: Dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_wire(cls, raw: Any, name: str) -> Optional["Occurrence"]:
        if not isinstance(raw, Mapping) or raw.get("name", name) != name:
            return None
        event_id, data = raw.get("eventId"), raw.get("data")
        if not isinstance(event_id, str) or not event_id:
            return None
        payload = dict(data) if isinstance(data, Mapping) else {} if data is None else {"value": data}
        return cls(event_id=event_id, name=name, timestamp=_text(raw.get("timestamp")), data=payload)

    def summary(self) -> Dict[str, Any]:
        return {"event_id": self.event_id, "name": self.name, "timestamp": self.timestamp, "data": self.data}


@dataclass(frozen=True)
class Batch:
    events: tuple[Occurrence, ...] = ()
    cursor: Optional[str] = None
    truncated: bool = False
    problem: str = ""

    def summary(self) -> Dict[str, Any]:
        return {
            "events": [event.summary() for event in self.events],
            "cursor": self.cursor,
            "truncated": self.truncated,
            "problem": self.problem,
        }


class _Trouble(Exception):
    pass


class _StaleCursor(Exception):
    pass


class _ChangedEvent(Exception):
    pass


class _NoPush(Exception):
    pass


@dataclass(eq=False)
class _Stream:
    frames: "asyncio.Queue[tuple[str, Mapping[str, Any]]]" = field(default_factory=asyncio.Queue)
    sent: asyncio.Event = field(default_factory=asyncio.Event)
    request_id: Any = None


class StreamTap:

    def __init__(self) -> None:
        self.param_headers: Dict[str, Dict[tuple[str, ...], str]] = {}
        self._streams: Dict[Any, _Stream] = {}
        self._opening: Optional[_Stream] = None
        self._lock = asyncio.Lock()

    def wrap(self, read: Any, write: Any) -> tuple[Any, Any, asyncio.Event]:
        """The two streams to give the session, and an event set once the transport has ended."""
        ended = asyncio.Event()
        return _TappedRead(read, self._incoming, ended), _TappedWrite(write, self._outgoing), ended

    @contextlib.asynccontextmanager
    async def open(self, send: Any) -> AsyncIterator[tuple[_Stream, "asyncio.Task[Any]"]]:
        stream = _Stream()
        call: Optional["asyncio.Task[Any]"] = None
        try:
            async with self._lock:
                self._opening = stream
                call = asyncio.create_task(send())
                sent = asyncio.create_task(stream.sent.wait())
                try:
                    await asyncio.wait({call, sent}, return_when=asyncio.FIRST_COMPLETED)
                finally:
                    self._opening = None
                    sent.cancel()
            yield stream, call
        finally:
            try:
                if call is not None:
                    call.cancel()
                    await asyncio.gather(call, return_exceptions=True)
            finally:
                self._streams.pop(stream.request_id, None)

    def _incoming(self, item: Any) -> bool:
        from mcp.shared.message import SessionMessage
        from mcp_types import JSONRPCNotification

        if not isinstance(item, SessionMessage) or not isinstance(item.message, JSONRPCNotification):
            return False
        method, params = item.message.method, item.message.params or {}
        if not method.startswith(PREFIX):
            return False
        key = _mapping(params.get("_meta")).get(SUBSCRIPTION_ID)
        stream = self._streams.get(key) if isinstance(key, (str, int)) else None
        if stream is not None:
            stream.frames.put_nowait((method.removeprefix(PREFIX), params))
        return True

    def _outgoing(self, item: Any) -> None:
        from mcp.shared.inbound import mcp_param_headers
        from mcp.shared.message import ClientMessageMetadata, SessionMessage
        from mcp_types import JSONRPCRequest

        if not isinstance(item, SessionMessage) or not isinstance(item.message, JSONRPCRequest):
            return
        message, metadata = item.message, item.metadata
        if not message.method.startswith("events/"):
            return
        params = message.params or {}
        annotated = self.param_headers.get(params.get("name", ""))
        if annotated and isinstance(metadata, ClientMessageMetadata) and metadata.headers is not None:
            metadata.headers.update(mcp_param_headers(annotated, params.get("arguments") or {}))
        if message.method == "events/stream" and self._opening is not None:
            stream, self._opening = self._opening, None
            stream.request_id = message.id
            self._streams[message.id] = stream
            stream.sent.set()


class _Tapped:

    def __init__(self, inner: Any, seen: Any) -> None:
        self._inner = inner
        self._seen = seen

    async def aclose(self) -> None:
        await self._inner.aclose()

    async def __aenter__(self) -> Any:
        await self._inner.__aenter__()
        return self

    async def __aexit__(self, *exc: Any) -> Any:
        return await self._inner.__aexit__(*exc)


class _TappedRead(_Tapped):

    def __init__(self, inner: Any, seen: Any, ended: asyncio.Event) -> None:
        super().__init__(inner, seen)
        self._ended = ended

    @property
    def last_context(self) -> Any:
        return self._inner.last_context

    def __aiter__(self) -> "_TappedRead":
        return self

    async def __anext__(self) -> Any:
        return await self._next(self._inner.__anext__)

    async def receive(self) -> Any:
        return await self._next(self._inner.receive)

    async def _next(self, read: Any) -> Any:
        while True:
            try:
                item = await read()
            except Exception:
                self._ended.set()
                raise
            if not self._seen(item):
                return item


class _TappedWrite(_Tapped):

    async def send(self, item: Any) -> None:
        self._seen(item)
        await self._inner.send(item)


class EventChannel:

    def __init__(self, connection: "McpConnection") -> None:
        self.connection = connection
        self.tap = StreamTap()
        self._types: Dict[str, EventType] = {}
        self._listed_at = 0.0
        self._listed_from: Any = None
        self._reviving = asyncio.Lock()
        self._revive_after = 0.0
        self._revive_delay = RETRY_SECONDS[0]

    async def types(self, *, refresh: bool = False) -> List[EventType]:
        session = self._session()
        fresh = self._listed_from is session and time.monotonic() - self._listed_at < CATALOG_SECONDS
        if refresh or not fresh:
            await self._list(session)
        return list(self._types.values())

    async def watch(
        self,
        name: str,
        arguments: Optional[Mapping[str, Any]] = None,
        cursor: Optional[str] = None,
        *,
        max_age_ms: Optional[int] = None,
    ) -> AsyncIterator[Batch]:
        """Yield what happens from ``cursor`` on, or from now without one, until closed.

        Raises ``EventsUnsupported`` when this can never work as asked, and
        ``SubscriptionEnded`` when the server ends it for good.
        """
        wanted = dict(arguments or {})
        watching = _Watching(name=name, arguments=wanted, cursor=cursor, max_age_ms=max_age_ms)
        failures = 0
        changed = False
        while True:
            began = time.monotonic()
            try:
                await self._live()
                event = await self._event(name, wanted, refresh=changed)
                rounds = self._rounds(event, watching)
                async with contextlib.aclosing(rounds):
                    async for batch in rounds:
                        if not batch.problem:
                            failures, changed = 0, False
                            watching.started = True
                            watching.cursor = batch.cursor
                            watching.gap = False
                        yield batch
            except (EventsUnsupported, SubscriptionEnded):
                raise
            except _NoPush:
                watching.push = False
                continue
            except _StaleCursor:
                watching.cursor, watching.gap = None, True
                failures += 1
            except _ChangedEvent as exc:
                if changed:
                    raise SubscriptionEnded(str(exc)) from None
                changed = True
                failures += 1
            except Exception as exc:
                failures = 1 if time.monotonic() - began > RETRY_SECONDS[1] else failures + 1
                logger.debug("listening for %s on %s failed", name, self.connection.name, exc_info=True)
                if failures > 1:
                    yield Batch(cursor=watching.cursor, problem=self._describe(exc))
            else:
                failures += 1
            await asyncio.sleep(_backoff(failures))

    async def _rounds(self, event: EventType, watching: "_Watching") -> AsyncIterator[Batch]:
        push = watching.push and "push" in event.delivery
        rounds = self._pushed(event, watching) if push else self._polled(event, watching)
        async with contextlib.aclosing(rounds):
            async for batch in rounds:
                yield batch

    async def _polled(self, event: EventType, watching: "_Watching") -> AsyncIterator[Batch]:
        cursor = watching.cursor
        while True:
            result = await self._ask("events/poll", watching.params(cursor), watching, seconds=REQUEST_SECONDS)
            events = result.get("events")
            occurrences = [Occurrence.from_wire(raw, event.name) for raw in events] if isinstance(events, list) else []
            cursor = _cursor(result)
            yield Batch(
                events=tuple(item for item in occurrences if item is not None),
                cursor=cursor,
                truncated=result.get("truncated") is True or watching.gap,
            )
            if result.get("hasMore") is True:
                await asyncio.sleep(0 if occurrences else POLL_FLOOR_SECONDS)
            else:
                await asyncio.sleep(_poll_seconds(result.get("nextPollMs")))

    async def _pushed(self, event: EventType, watching: "_Watching") -> AsyncIterator[Batch]:
        params = watching.params(watching.cursor)

        def send() -> Any:
            return self._ask("events/stream", params, watching, seconds=None)

        patience = CONFIRM_SECONDS
        async with self.tap.open(send) as (stream, call):
            while True:
                frame = await self._frame(stream, call, patience)
                if frame is None:
                    return
                kind, body = frame
                if kind == "active":
                    granted = body.get("heartbeatMs")
                    usable = isinstance(granted, (int, float)) and granted > 0
                    patience = 3 * (granted / 1000 if usable else HEARTBEAT_SECONDS)
                    yield Batch(cursor=_cursor(body) or watching.cursor, truncated=body.get("truncated") is True or watching.gap)
                elif kind == "event":
                    occurrence = Occurrence.from_wire(body, event.name)
                    if occurrence is not None:
                        yield Batch(events=(occurrence,), cursor=_cursor(body) or watching.cursor)
                elif kind == "heartbeat":
                    yield Batch(cursor=_cursor(body) or watching.cursor)
                elif kind == "error":
                    yield Batch(
                        cursor=watching.cursor,
                        problem=f"{self.connection.name} had trouble with an event and is trying again.",
                    )
                elif kind == "terminated":
                    raise self._ended(_mapping(body.get("error")), watching)

    async def _frame(
        self, stream: _Stream, call: "asyncio.Task[Any]", patience: float
    ) -> Optional[tuple[str, Mapping[str, Any]]]:
        if not stream.frames.empty():
            return stream.frames.get_nowait()
        waiting = asyncio.create_task(stream.frames.get())
        try:
            await asyncio.wait({waiting, call}, timeout=patience, return_when=asyncio.FIRST_COMPLETED)
            if waiting.done():
                return waiting.result()
            if not call.done():
                raise _Trouble(f"{self.connection.name} stopped answering.")
            call.result()
            return None
        finally:
            waiting.cancel()

    async def _event(self, name: str, arguments: Mapping[str, Any], *, refresh: bool) -> EventType:
        server = self.connection.name
        if not self.connection.supports_events:
            raise EventsUnsupported(f"{server} doesn't send events.")
        await self.types(refresh=refresh)
        if name not in self._types:
            await self.types(refresh=True)
        event = self._types.get(name)
        if event is None:
            known = ", ".join(sorted(self._types)) or "none"
            raise EventsUnsupported(f"{server} has no event called {name} (it has: {known}).")
        if not {"push", "poll"} & set(event.delivery):
            raise EventsUnsupported(
                f"{server} sends {name} only to a public web address, which this computer doesn't have."
            )
        wrong = _invalid(event.input_schema, arguments)
        if wrong:
            raise EventsUnsupported(f"{name} can't be used with these filters: {wrong}")
        return event

    async def _list(self, session: Any) -> None:
        from mcp.shared.inbound import find_invalid_x_mcp_header, x_mcp_header_map

        found: Dict[str, EventType] = {}
        params: Dict[str, Any] = {}
        for _ in range(MAX_PAGES):
            try:
                result = await self._request("events/list", params, REQUEST_SECONDS)
            except Exception as exc:
                if _code(exc) == METHOD_NOT_FOUND:
                    raise EventsUnsupported(f"{self.connection.name} doesn't send events.") from None
                raise
            listed = result.get("events")
            for raw in listed if isinstance(listed, list) else []:
                event = EventType.from_wire(raw)
                if event is None:
                    continue
                if find_invalid_x_mcp_header(event.input_schema) is not None:
                    logger.warning("dropped event %r of %s: invalid x-mcp-header", event.name, self.connection.name)
                    continue
                found[event.name] = event
            cursor = result.get("nextCursor")
            if not isinstance(cursor, str) or not cursor:
                break
            params = {"cursor": cursor}
        self._types = found
        self.tap.param_headers = {name: x_mcp_header_map(event.input_schema) for name, event in found.items()}
        self._listed_from, self._listed_at = session, time.monotonic()

    async def _ask(
        self, method: str, params: Dict[str, Any], watching: "_Watching", *, seconds: Optional[float]
    ) -> Dict[str, Any]:
        try:
            return await self._request(method, params, seconds)
        except Exception as exc:
            code = _code(exc)
            if code is None:
                raise
            data = _mapping(_error(exc).data)
            if code == METHOD_NOT_FOUND or (code == UNSUPPORTED and data.get("feature") == "deliveryMode"):
                if method == "events/stream" and "poll" in self._types[watching.name].delivery:
                    raise _NoPush from None
                raise EventsUnsupported(f"{self.connection.name} can't send {watching.name} to this app.") from None
            if code == INVALID_PARAMS and data.get("field") == "cursor" and watching.cursor is not None:
                raise _StaleCursor from None
            if code in {INVALID_PARAMS, NOT_FOUND, FORBIDDEN, UNSUPPORTED}:
                raise self._ended({"code": code, "message": str(exc), "data": data}, watching) from None
            raise

    async def _request(self, method: str, params: Dict[str, Any], seconds: Optional[float]) -> Dict[str, Any]:
        import mcp_types as types
        from pydantic import TypeAdapter

        class EventRequest(types.Request[Dict[str, Any], str]):
            name_param = "name" if "name" in params else None

        session = self._session()
        request = EventRequest(method=method, params=dict(params))
        answer: Dict[str, Any] = await session.send_request(
            request, TypeAdapter(Dict[str, Any]), request_read_timeout_seconds=seconds
        )
        return answer

    def _ended(self, error: Mapping[str, Any], watching: "_Watching") -> Exception:
        server, name, code = self.connection.name, watching.name, error.get("code")
        data = _mapping(error.get("data"))
        kind = SubscriptionEnded if watching.started else EventsUnsupported
        if code == FORBIDDEN:
            return kind(f"{server} doesn't allow this account to receive {name}.")
        if watching.started and (code == NOT_FOUND or data.get("reason") == "schema_changed"):
            return _ChangedEvent(f"{server} no longer offers {name} in this form.")
        if code == NOT_FOUND:
            return kind(f"{server} has no event called {name}.")
        detail = _text(data.get("detail")) or _text(error.get("message"))
        return kind(f"{server} refused {name}: {_line(detail) or 'it gave no reason'}")

    def _session(self) -> Any:
        session = self.connection.session
        if session is None:
            raise _Trouble(f"{self.connection.name} is not connected.")
        return session

    async def _live(self) -> None:
        connection = self.connection
        name, status = connection.name, connection.status
        if status.state == "disabled" or not connection.config.enabled:
            raise EventsUnsupported(f"{name} is switched off.")
        if status.state == "failed":
            async with self._reviving:
                if status.state == "failed" and time.monotonic() >= self._revive_after:
                    self._revive_after = time.monotonic() + self._revive_delay
                    self._revive_delay = min(self._revive_delay * 2, RETRY_SECONDS[1])
                    await connection.restart()
        await connection.wait_settled(connection.config.connect_timeout_seconds + 5)
        if status.state == "needs_auth":
            raise _Trouble(f"{name} needs you to sign in.")
        if status.state != "connected":
            raise _Trouble(status.error and f"{name} is not connected: {status.error}" or f"{name} is not connected.")
        self._revive_delay = RETRY_SECONDS[0]

    def _describe(self, exc: BaseException) -> str:
        if isinstance(exc, _Trouble):
            return str(exc)
        if _code(exc) is not None:
            return f"{self.connection.name} answered with an error."
        return f"{self.connection.name} can't be reached."


@dataclass
class _Watching:
    name: str
    arguments: Dict[str, Any]
    cursor: Optional[str]
    max_age_ms: Optional[int]
    push: bool = True
    started: bool = False
    gap: bool = False

    def params(self, cursor: Optional[str]) -> Dict[str, Any]:
        params: Dict[str, Any] = {"name": self.name, "arguments": self.arguments}
        if cursor is not None:
            params["cursor"] = cursor
            if self.max_age_ms is not None:
                params["maxAgeMs"] = self.max_age_ms
        return params


def _text(value: Any) -> str:
    return value if isinstance(value, str) else ""


def _mapping(value: Any) -> Dict[str, Any]:
    return dict(value) if isinstance(value, Mapping) else {}


def _line(text: str) -> str:
    return " ".join(text.split())[:300]


def _cursor(body: Mapping[str, Any]) -> Optional[str]:
    cursor = body.get("cursor")
    return cursor if isinstance(cursor, str) else None


def _error(exc: BaseException) -> Any:
    from mcp.shared.exceptions import MCPError

    return exc.error if isinstance(exc, MCPError) else None


def _code(exc: BaseException) -> Optional[int]:
    error = _error(exc)
    return error.code if error is not None else None


def _poll_seconds(hint: Any) -> float:
    usable = isinstance(hint, (int, float)) and not isinstance(hint, bool)
    seconds = hint / 1000 if usable else POLL_DEFAULT_SECONDS
    return min(max(seconds, POLL_FLOOR_SECONDS), POLL_CEILING_SECONDS)


def _backoff(failures: int) -> float:
    if failures <= 0:
        return 0.0
    first, most = RETRY_SECONDS
    ceiling = min(first * 2 ** min(failures - 1, 10), most)
    return ceiling * (0.5 + random.random() / 2)


def _invalid(schema: Mapping[str, Any], arguments: Mapping[str, Any]) -> str:
    from jsonschema import Draft202012Validator
    from jsonschema.exceptions import best_match

    try:
        error = best_match(Draft202012Validator(dict(schema)).iter_errors(dict(arguments)))
    except Exception:
        return ""
    if error is None:
        return ""
    where = ".".join(str(part) for part in error.absolute_path)
    return _line(f"{where}: {error.message}" if where else error.message)
