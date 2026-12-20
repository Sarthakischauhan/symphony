from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from coding_agent.addons.persistence.jsonl import JsonlPersistence

_ACTIVE_MENTION = re.compile(r"(?<!\S)#([^\s#]*)$")


@dataclass(frozen=True)
class ThreadOption:
    session_id: str
    handle: str
    title: str
    description: str


async def load_thread_options(store: JsonlPersistence) -> tuple[ThreadOption, ...]:
    from coding_agent.addons.persistence.threads import list_threads
    from coding_agent.tui.screens.resume import _relative_time

    return tuple(
        ThreadOption(
            thread.session_id,
            thread.handle,
            thread.title,
            f"{_relative_time(thread.updated_at)} · {thread.message_count} messages",
        )
        for thread in await list_threads(store)
    )


def active_thread_mention(value: str) -> tuple[int, str] | None:
    match = _ACTIVE_MENTION.search(value)
    if match is None:
        return None
    return match.start(), match.group(1)


def complete_thread_mention(value: str, handle: str) -> tuple[str, int]:
    active = active_thread_mention(value)
    start = len(value) if active is None else active[0]
    completed = f"{value[:start]}#{handle} "
    return completed, len(completed)


def thread_matches(options: tuple[ThreadOption, ...], query: str, *, current: str) -> tuple[ThreadOption, ...]:
    needle = query.lower()
    return tuple(
        option
        for option in options
        if option.session_id != current and (needle in option.handle.lower() or needle in option.title.lower())
    )
