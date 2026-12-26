from __future__ import annotations

import re
from dataclasses import dataclass

from coding_agent.addons.persistence.jsonl import JsonlPersistence, SessionSummary

_SEPARATORS = re.compile(r"[\W_]+")
_SLUG_CHARS = 32
_ID_CHARS = 8


@dataclass(frozen=True)
class Thread:
    session_id: str
    handle: str
    title: str
    updated_at: str
    message_count: int


def thread_handle(session_id: str, title: str) -> str:
    slug = _SEPARATORS.sub("-", title.lower()).strip("-")[:_SLUG_CHARS].strip("-")
    return f"{slug or 'thread'}-{session_id[:_ID_CHARS]}"


async def list_threads(store: JsonlPersistence) -> tuple[Thread, ...]:
    return tuple(
        _thread(item)
        for item in await store.list_sessions()
        if item.client == store.client and item.message_count
    )


async def find_thread(store: JsonlPersistence, reference: str) -> Thread:
    wanted = reference.strip().removeprefix("#")
    matches = [
        thread
        for thread in await list_threads(store)
        if wanted == thread.session_id or f"-{wanted}".endswith(f"-{thread.session_id[:_ID_CHARS]}")
    ]
    if not matches:
        raise ValueError(f"no thread matches #{wanted}")
    if len(matches) > 1:
        choices = ", ".join(thread.session_id for thread in matches)
        raise ValueError(f"#{wanted} matches several threads; pass one full session id: {choices}")
    return matches[0]


def _thread(item: SessionSummary) -> Thread:
    return Thread(
        session_id=item.session_id,
        handle=thread_handle(item.session_id, item.first_message),
        title=" ".join(item.first_message.split()) or "Untitled conversation",
        updated_at=item.updated_at,
        message_count=item.message_count,
    )
