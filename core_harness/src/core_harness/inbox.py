from __future__ import annotations

import asyncio
import hashlib
import html
import json
import logging
import re
import time
import uuid
from dataclasses import dataclass
from typing import (
    Any,
    Awaitable,
    Collection,
    Dict,
    Iterable,
    List,
    Literal,
    Optional,
    Protocol,
    Sequence,
    Set,
    Tuple,
    TypeVar,
)

from core_ai.content import text_from_content
from core_ai.types import Content, Message
from pydantic import BaseModel, ConfigDict, Field, field_validator

from core_harness.addons import Addon
from core_harness.context import ENVELOPE_TAG, bound_tool_result

logger = logging.getLogger(__name__)
T = TypeVar("T")

Origin = Literal["user", "automated"]
ItemState = Literal["pending", "claimed", "delivered"]
Delivery = Literal["steer", "queue"]
USER_KIND = "user"
CLAIM_RETRY_SECONDS = 1.0
PREVIEW_CHARS = 300
_SESSION_ID = re.compile(r"[^\s/\\\x00-\x1f\x7f]{1,200}")
_ENVELOPE = re.compile(rf"<{ENVELOPE_TAG}((?: [a-z_]+=\"[^\"]*\")*)>\n(.*)\n</{ENVELOPE_TAG}>", re.DOTALL)
_ATTRIBUTE = re.compile(r' ([a-z_]+)="([^"]*)"')


class InboxError(RuntimeError):
    pass


class InboxConflict(InboxError):
    pass


class InboxOwnershipError(InboxError):
    pass


class InboxItem(BaseModel):
    model_config = ConfigDict(frozen=True)

    session_id: str
    kind: str = Field(min_length=1, max_length=64)
    content: Content
    origin: Origin = "automated"
    wake: bool = False
    delivery: Delivery = "steer"
    key: str = Field(default_factory=lambda: uuid.uuid4().hex, min_length=1, max_length=256)
    source_id: str = ""
    payload: Dict[str, Any] = Field(default_factory=dict)
    id: str = Field(default_factory=lambda: uuid.uuid4().hex, min_length=1, max_length=128)
    created_at: float = Field(default_factory=time.time)
    sequence: int = 0
    state: ItemState = "pending"

    @field_validator("session_id")
    @classmethod
    def _session(cls, value: str) -> str:
        return validate_session_id(value)

    @property
    def text(self) -> str:
        return text_from_content(self.content)

    def digest(self) -> str:
        body = json.dumps([self.kind, self.origin, self.wake, self.source_id, self.content, self.payload],
                          sort_keys=True, separators=(",", ":"), default=str)
        return hashlib.sha256(body.encode()).hexdigest()


@dataclass(frozen=True)
class PutResult:
    item: InboxItem
    accepted: bool
    durable: bool = True


@dataclass(frozen=True)
class InboxStats:
    pending: int = 0
    waking: int = 0
    claimed: int = 0
    delivered: int = 0


class InboxStore(Protocol):
    async def put(self, item: InboxItem) -> PutResult: ...

    async def claim(self, session_id: str, *, owner: str, limit: int, max_chars: int) -> List[InboxItem]: ...

    async def claim_item(self, session_id: str, item_id: str, *, owner: str,
                         delivery: Optional[Delivery] = None) -> Optional[InboxItem]: ...

    async def redirect(self, session_id: str, item_id: str, delivery: Delivery) -> bool: ...

    async def withdraw(self, session_id: str, item_id: str) -> Optional[InboxItem]: ...

    async def transfer(self, session_id: str, item_id: str, target_session_id: str) -> bool: ...

    async def acknowledge(self, session_id: str, *, owner: str, ids: Sequence[str]) -> None: ...

    async def release(self, session_id: str, *, owner: str, ids: Sequence[str]) -> None: ...

    async def recover(self, session_id: str, *, owner: str, delivered: Collection[str]) -> int: ...

    async def stats(self, session_id: str) -> InboxStats: ...

    async def items(self, session_id: str, *, state: Optional[ItemState] = None,
                    limit: Optional[int] = None) -> List[InboxItem]: ...


class SessionRunHost(Protocol):
    async def run_automatically(self, session_id: str) -> bool: ...


class MemoryInboxStore:
    def __init__(self) -> None:
        self._items: Dict[str, InboxItem] = {}
        self._keys: Dict[Tuple[str, str], str] = {}
        self._owners: Dict[str, str] = {}
        self._sequence = 0

    async def put(self, item: InboxItem) -> PutResult:
        existing = self._keys.get((item.session_id, item.key))
        if existing is not None:
            return _duplicate_of(self._items[existing], item)
        if item.id in self._items:
            raise InboxConflict(f"inbox item id {item.id!r} is already used")
        self._sequence += 1
        stored = item.model_copy(update={"sequence": self._sequence, "state": "pending"})
        self._items[stored.id] = stored
        self._keys[(stored.session_id, stored.key)] = stored.id
        return PutResult(stored, accepted=True)

    async def claim(self, session_id: str, *, owner: str, limit: int, max_chars: int) -> List[InboxItem]:
        automated = [item for item in self._session(session_id, "pending") if item.origin == "automated"]
        batch = select_batch(automated, limit=limit, max_chars=max_chars)
        for item in batch:
            self._set(item, "claimed", owner)
        return [self._items[item.id] for item in batch]

    async def claim_item(self, session_id: str, item_id: str, *, owner: str,
                         delivery: Optional[Delivery] = None) -> Optional[InboxItem]:
        item = self._pending(session_id, item_id)
        if item is None or delivery not in (None, item.delivery):
            return None
        self._set(item, "claimed", owner)
        return self._items[item_id]

    async def redirect(self, session_id: str, item_id: str, delivery: Delivery) -> bool:
        item = self._pending(session_id, item_id)
        if item is None:
            return False
        self._items[item_id] = item.model_copy(update={"delivery": delivery})
        return True

    async def withdraw(self, session_id: str, item_id: str) -> Optional[InboxItem]:
        item = self._pending(session_id, item_id)
        if item is not None:
            del self._items[item_id]
            del self._keys[(item.session_id, item.key)]
        return item

    async def transfer(self, session_id: str, item_id: str, target_session_id: str) -> bool:
        item = self._pending(session_id, item_id)
        if item is None:
            return False
        del self._keys[(session_id, item.key)]
        self._items[item_id] = item.model_copy(update={"session_id": target_session_id})
        self._keys[(target_session_id, item.key)] = item_id
        return True

    async def acknowledge(self, session_id: str, *, owner: str, ids: Sequence[str]) -> None:
        for item in self._owned(session_id, owner, ids):
            self._set(item, "delivered", None)

    async def release(self, session_id: str, *, owner: str, ids: Sequence[str]) -> None:
        for item in self._owned(session_id, owner, ids):
            self._set(item, "pending", None)

    async def recover(self, session_id: str, *, owner: str, delivered: Collection[str]) -> int:
        released = 0
        for item in self._session(session_id, "claimed"):
            redeliver = item.id not in delivered
            released += redeliver
            self._set(item, "pending" if redeliver else "delivered", None)
        return released

    async def stats(self, session_id: str) -> InboxStats:
        rows = self._session(session_id)
        return InboxStats(pending=sum(item.state == "pending" for item in rows),
                          waking=sum(item.state == "pending" and item.wake and item.origin == "automated"
                                     for item in rows),
                          claimed=sum(item.state == "claimed" for item in rows),
                          delivered=sum(item.state == "delivered" for item in rows))

    async def items(self, session_id: str, *, state: Optional[ItemState] = None,
                    limit: Optional[int] = None) -> List[InboxItem]:
        rows = sorted(self._session(session_id, state), key=claim_order)
        return rows if limit is None else rows[:limit]

    def _pending(self, session_id: str, item_id: str) -> Optional[InboxItem]:
        item = self._items.get(item_id)
        return item if item is not None and (item.session_id, item.state) == (session_id, "pending") else None

    def _session(self, session_id: str, state: Optional[ItemState] = None) -> List[InboxItem]:
        return [item for item in self._items.values()
                if item.session_id == session_id and (state is None or item.state == state)]

    def _owned(self, session_id: str, owner: str, ids: Sequence[str]) -> List[InboxItem]:
        rows = [self._items.get(item_id) for item_id in ids]
        for item_id, item in zip(ids, rows):
            if item is None or item.session_id != session_id or item.state != "claimed" \
                    or self._owners.get(item_id) != owner:
                raise InboxOwnershipError(f"inbox item {item_id!r} is not claimed by this owner")
        return [item for item in rows if item is not None]

    def _set(self, item: InboxItem, state: ItemState, owner: Optional[str]) -> None:
        self._items[item.id] = self._items[item.id].model_copy(update={"state": state})
        if owner is None:
            self._owners.pop(item.id, None)
        else:
            self._owners[item.id] = owner


class SessionInbox:
    def __init__(self, harness: Any) -> None:
        self.harness = harness
        self.store: InboxStore = MemoryInboxStore()
        self.owner = _new_id()
        self.automatic_runs = 0
        self.paused: Optional[str] = None
        self._mounted = False
        self._used = False
        self._volatile: List[InboxItem] = []
        self._claimed: Dict[str, List[str]] = {}
        self._recovered: Set[str] = set()
        self._armed: Set[str] = set()
        self._retry_at = 0.0
        self._reported: Optional[str] = None
        self._host: Optional[SessionRunHost] = None
        self._signal = asyncio.Event()
        self._dispatcher: Optional[asyncio.Task[None]] = None

    def mount(self, store: InboxStore) -> None:
        if self._mounted:
            raise InboxError("an inbox store is already mounted on this harness")
        if self._used:
            raise InboxError("mount the inbox store before the inbox is used")
        self.store, self._mounted = store, True

    @property
    def session_id(self) -> str:
        return self.harness.current_session_id

    async def post(self, item: InboxItem, *, keep_unsaved: bool = True) -> PutResult:
        """Queue an item. Without ``keep_unsaved``, one that can't be stored raises and starts nothing."""
        self._used = True
        if item.origin == "automated":
            item = item.model_copy(update={
                "content": bound_tool_result(item.text, max_chars=self.harness.tool_result_max_chars)})
        try:
            result = await self.store.put(item)
        except InboxConflict:
            raise
        except Exception as exc:
            if not keep_unsaved:
                raise
            self._volatile.append(item)
            result = PutResult(item, accepted=True, durable=False)
            await self._failed("put", exc, item.id)
        if result.accepted or (result.item.id == item.id and result.item.state == "pending"):
            if item.wake:
                self._armed.add(result.item.id)
            await self.harness.emit("inbox_item_received", self._describe(result.item, durable=result.durable))
            if item.wake:
                self._signal.set()
        return result

    async def open(self, session_id: str) -> Optional[InboxItem]:
        self._used = True
        released = await self.released(session_id)
        return await self._take(session_id, released[0]) if released else None

    async def released(self, session_id: Optional[str] = None) -> List[InboxItem]:
        if not self._armed or self._retrying:
            return []
        session_id = session_id or self.session_id
        await self._guard("recover", None, self._recover(session_id))
        return [item for item in await self.user_items(session_id) if item.id in self._armed]

    @property
    def _retrying(self) -> bool:
        return time.monotonic() < self._retry_at

    async def _take(self, session_id: str, item: InboxItem,
                    delivery: Optional[Delivery] = None) -> Optional[InboxItem]:
        if item in self._volatile:
            self._volatile.remove(item)
            self._armed.discard(item.id)
            return item
        try:
            claimed = await self.store.claim_item(session_id, item.id, owner=self.owner, delivery=delivery)
        except Exception as exc:
            await self._retry_later("claim", exc, item.id)
            return None
        if claimed is not None:
            self._armed.discard(item.id)
            self._claimed.setdefault(session_id, []).append(claimed.id)
        return claimed

    async def _retry_later(self, operation: str, exc: Exception, inbox_id: str = "") -> None:
        self._retry_at = time.monotonic() + CLAIM_RETRY_SECONDS
        asyncio.get_running_loop().call_later(CLAIM_RETRY_SECONDS, self._signal.set)
        await self._failed(operation, exc, inbox_id)

    async def user_items(self, session_id: Optional[str] = None) -> List[InboxItem]:
        session_id = session_id or self.session_id
        stored = await self._guard("items", [], self.store.items(session_id, state="pending"))
        rows = [item for item in (*self._fallback(session_id), *stored) if item.origin == "user"]
        return sorted(rows, key=opening_order)

    async def redirect(self, item_id: str, delivery: Delivery, *, session_id: Optional[str] = None) -> bool:
        session_id = session_id or self.session_id
        for index, item in enumerate(self._volatile):
            if (item.session_id, item.id) == (session_id, item_id):
                self._volatile[index] = item.model_copy(update={"delivery": delivery})
                break
        else:
            if not await self._guard("redirect", False, self.store.redirect(session_id, item_id, delivery)):
                return False
        if delivery == "steer":
            self._armed.add(item_id)
            self._signal.set()
        return True

    async def withdraw(self, item_id: str, *, session_id: Optional[str] = None) -> Optional[InboxItem]:
        session_id = session_id or self.session_id
        for item in self._volatile:
            if (item.session_id, item.id) == (session_id, item_id):
                self._volatile.remove(item)
                return item
        return await self._guard("withdraw", None, self.store.withdraw(session_id, item_id))

    async def transfer(self, item_id: str, target_session_id: str, *, session_id: Optional[str] = None) -> bool:
        session_id = session_id or self.session_id
        for index, item in enumerate(self._volatile):
            if (item.session_id, item.id) == (session_id, item_id):
                self._volatile[index] = item.model_copy(update={"session_id": target_session_id})
                break
        else:
            moving = self.store.transfer(session_id, item_id, target_session_id)
            if not await self._guard("transfer", False, moving):
                return False
        self._armed.discard(item_id)
        return True

    def unpause(self) -> None:
        self.automatic_runs, self.paused, self._reported = 0, None, None

    async def resume(self) -> None:
        self.unpause()
        self._retry_at = 0.0
        self._armed.update(item.id for item in await self.user_items())
        self._signal.set()

    async def deliver(self, session_id: str) -> List[InboxItem]:
        self._used = True
        config = self.harness.config
        steers = await self._deliver_steers(session_id, config.inbox_batch_items, config.inbox_batch_chars)
        limit = config.inbox_batch_items - len(steers)
        max_chars = config.inbox_batch_chars - _size(steers)
        return [*steers, *await self._deliver_automated(session_id, limit, max_chars)]

    async def _deliver_steers(self, session_id: str, limit: int, max_chars: int) -> List[InboxItem]:
        steers = [item for item in await self.released(session_id) if item.delivery == "steer"]
        batch: List[InboxItem] = []
        for item in select_batch(steers, limit=limit, max_chars=max_chars):
            taken = await self._take(session_id, item, "steer")
            if taken is None:
                break
            batch.append(taken)
        return batch

    async def _deliver_automated(self, session_id: str, limit: int, max_chars: int) -> List[InboxItem]:
        if limit <= 0 or max_chars <= 0:
            return []
        automated = [item for item in self._fallback(session_id) if item.origin == "automated"]
        batch = select_batch(automated, limit=limit, max_chars=max_chars)
        for item in batch:
            self._volatile.remove(item)
        limit, max_chars = limit - len(batch), max_chars - _size(batch)
        if limit > 0 and max_chars > 0:
            claimed = await self._guard("claim", [], self._claim(session_id, limit, max_chars))
            self._claimed.setdefault(session_id, []).extend(item.id for item in claimed)
            batch.extend(claimed)
        self._armed.difference_update(item.id for item in batch)
        return batch

    async def acknowledge(self, session_id: str, messages: Sequence[Message], refused: Collection[str] = ()) -> None:
        """Settle the claimed items that are in the saved ``messages`` or were ``refused``; keep the rest."""
        claimed = self._claimed.pop(session_id, [])
        settled = delivered_ids(messages) | set(refused) if claimed else set()
        ids = [item_id for item_id in claimed if item_id in settled]
        if kept := [item_id for item_id in claimed if item_id not in settled]:
            self._claimed[session_id] = kept
        if ids:
            await self._guard("acknowledge", None, self.store.acknowledge(session_id, owner=self.owner, ids=ids))

    async def release(self, session_id: str) -> None:
        ids = self._claimed.pop(session_id, [])
        if ids:
            await self._guard("release", None, self.store.release(session_id, owner=self.owner, ids=ids))

    async def has_waking(self, session_id: str) -> bool:
        if any(item.wake and item.origin == "automated" for item in self._fallback(session_id)):
            return True
        if any(item.delivery == "steer" for item in await self.released(session_id)):
            return True
        stats = await self._guard("stats", InboxStats(), self._stats(session_id))
        return stats.waking > 0

    async def stats(self, session_id: Optional[str] = None) -> InboxStats:
        session_id = session_id or self.session_id
        stats = await self._guard("stats", InboxStats(), self._stats(session_id))
        volatile = self._fallback(session_id)
        return InboxStats(pending=stats.pending + len(volatile),
                          waking=stats.waking + sum(item.wake and item.origin == "automated" for item in volatile),
                          claimed=stats.claimed, delivered=stats.delivered)

    async def begin_run(self, session_id: str, *, automatic: bool) -> None:
        if automatic:
            self.automatic_runs += 1
            return
        self.unpause()
        self._armed.update(item.id for item in await self.user_items(session_id) if item.delivery == "steer")

    async def end_run(self, session_id: str, status: str) -> None:
        await self.release(session_id)
        if status != "completed":
            self.paused = status
        self._signal.set()

    def serve(self, host: SessionRunHost) -> None:
        if self._dispatcher is not None and not self._dispatcher.done():
            raise InboxError("the inbox is already served by a host")
        self._host = host
        self._dispatcher = asyncio.create_task(self._dispatch(), name=f"inbox:{self.harness.agent_id}")
        self._signal.set()

    def poke(self) -> None:
        self._signal.set()

    async def close(self) -> None:
        task, self._dispatcher, self._host = self._dispatcher, None, None
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def waiting(self, session_id: Optional[str] = None) -> List[str]:
        return sorted(item.id for item in await self._waiting(session_id or self.session_id))

    async def _waiting(self, session_id: str) -> List[InboxItem]:
        if not self._armed:
            return []
        pending = [*self._fallback(session_id), *await self.store.items(session_id, state="pending")]
        self._armed &= {item.id for item in pending}
        return [item for item in pending if item.id in self._armed]

    async def _dispatch(self) -> None:
        while self._dispatcher is asyncio.current_task():
            await self._signal.wait()
            self._signal.clear()
            try:
                await self._wake()
            except Exception:
                logger.exception("inbox dispatch failed")

    async def _wake(self) -> None:
        host, session_id = self._host, self.session_id
        if host is None or self.harness.running or self._retrying:
            return
        waiting = await self._waiting(session_id)
        if not waiting:
            return
        inputs = sum(item.origin == "user" for item in waiting)
        reason = self._suppression(inputs=inputs)
        if reason is None:
            await host.run_automatically(session_id)
        elif reason != self._reported:
            self._reported = reason
            await self.harness.emit("inbox_wake_suppressed", {
                "reason": reason, "pending": len(waiting), "inputs": inputs,
                "inbox_ids": sorted(item.id for item in waiting),
                "automatic_runs": self.automatic_runs, "wake_budget": self.harness.config.inbox_wake_budget})

    def _suppression(self, *, inputs: int) -> Optional[str]:
        if self.paused is not None:
            return self.paused
        if inputs:
            return None
        budget = self.harness.config.inbox_wake_budget
        return "budget" if budget is not None and self.automatic_runs >= budget else None

    def _fallback(self, session_id: str) -> List[InboxItem]:
        return [item for item in self._volatile if item.session_id == session_id]

    async def _claim(self, session_id: str, limit: int, max_chars: int) -> List[InboxItem]:
        await self._recover(session_id)
        return await self.store.claim(session_id, owner=self.owner, limit=limit, max_chars=max_chars)

    async def _stats(self, session_id: str) -> InboxStats:
        await self._recover(session_id)
        return await self.store.stats(session_id)

    async def _recover(self, session_id: str) -> None:
        if session_id in self._recovered:
            return
        if (await self.store.stats(session_id)).claimed:
            messages = await self.harness.persistence.load_conversation(session_id=session_id)
            await self.store.recover(session_id, owner=self.owner, delivered=delivered_ids(messages))
        self._recovered.add(session_id)

    async def _guard(self, operation: str, fallback: T, pending: Awaitable[T]) -> T:
        try:
            return await pending
        except Exception as exc:
            await self._failed(operation, exc)
            return fallback

    async def _failed(self, operation: str, exc: Exception, inbox_id: str = "") -> None:
        logger.warning("inbox %s failed: %s", operation, exc)
        await self.harness.emit("inbox_failed", {"operation": operation, "inbox_id": inbox_id,
                                                 "error_type": type(exc).__name__, "message": str(exc)})

    def _describe(self, item: InboxItem, *, durable: bool) -> Dict[str, Any]:
        return {"inbox_id": item.id, "kind": item.kind, "origin": item.origin, "source_id": item.source_id,
                "wake": item.wake, "delivery": item.delivery, "durable": durable, "payload": dict(item.payload),
                "preview": item.text[:PREVIEW_CHARS], "inbox_session_id": item.session_id}


class InboxAddon(Addon):
    name = "inbox"

    def __init__(self, store: InboxStore) -> None:
        self.store = store

    def attach(self, harness: Any) -> None:
        harness.inbox.mount(self.store)


def validate_session_id(session_id: Any) -> str:
    if not isinstance(session_id, str) or not _SESSION_ID.fullmatch(session_id):
        raise ValueError(f"invalid inbox session id: {session_id!r}")
    return session_id


def claim_order(item: InboxItem) -> Tuple[bool, int, float]:
    return item.origin != "user", item.sequence, item.created_at


def opening_order(item: InboxItem) -> Tuple[bool, int, float]:
    return item.delivery != "steer", item.sequence, item.created_at


def select_batch(items: Iterable[InboxItem], *, limit: int, max_chars: int) -> List[InboxItem]:
    batch: List[InboxItem] = []
    used = 0
    for item in sorted(items, key=claim_order):
        size = len(item.text)
        if batch and (len(batch) >= limit or used + size > max_chars):
            break
        batch.append(item)
        used += size
    return batch


def render_envelope(item: InboxItem) -> str:
    fields = (("id", item.id), ("kind", item.kind), ("source", item.source_id))
    attributes = "".join(f' {name}="{html.escape(value, quote=True)}"' for name, value in fields if value)
    return f"<{ENVELOPE_TAG}{attributes}>\n{_escape_body(item.text)}\n</{ENVELOPE_TAG}>"


def parse_envelope(text: str) -> Optional[Tuple[Dict[str, str], str]]:
    match = _ENVELOPE.fullmatch(text)
    if match is None:
        return None
    attributes = {name: html.unescape(value) for name, value in _ATTRIBUTE.findall(match.group(1))}
    return attributes, _unescape_body(match.group(2))


def inbox_message(item: InboxItem) -> Message:
    if item.origin == "user":
        return Message(role="user", content=item.content, id=item.id)
    return Message(role="user", content=render_envelope(item))


def delivered_ids(messages: Iterable[Message]) -> Set[str]:
    found: Set[str] = set()
    for message in messages:
        if message.role != "user":
            continue
        if message.id:
            found.add(message.id)
        parsed = parse_envelope(text_from_content(message.content))
        if parsed is not None and parsed[0].get("id"):
            found.add(parsed[0]["id"])
    return found


def _size(items: Iterable[InboxItem]) -> int:
    return sum(len(item.text) for item in items)


def _new_id() -> str:
    return uuid.uuid4().hex


def _duplicate_of(existing: InboxItem, item: InboxItem) -> PutResult:
    if existing.digest() != item.digest():
        raise InboxConflict(f"inbox key {item.key!r} was already used for different content")
    return PutResult(existing, accepted=False)


def _escape_body(text: str) -> str:
    return text.replace(f"</{ENVELOPE_TAG}", f"&lt;/{ENVELOPE_TAG}").replace(f"<{ENVELOPE_TAG}", f"&lt;{ENVELOPE_TAG}")


def _unescape_body(text: str) -> str:
    return text.replace(f"&lt;/{ENVELOPE_TAG}", f"</{ENVELOPE_TAG}").replace(f"&lt;{ENVELOPE_TAG}", f"<{ENVELOPE_TAG}")
