"""One small, tool-free model call about a finished turn, dropped when the session moves on.

Turn recaps and session titles are both this call with a different prompt and limits.
"""

from __future__ import annotations

import asyncio
import json
import unicodedata
from contextlib import aclosing
from typing import Callable

from core_ai.content import text_from_content
from core_ai.models import get_model
from core_ai.registry import ModelRegistry
from core_ai.types import Message
from core_harness.context import is_turn_context

from coding_agent.storage.sanitize import sanitize_text
from core_harness import HarnessResult

_ABANDON_EVENTS = frozenset({"incomplete", "toolcall_start", "toolcall_delta", "toolcall_arguments"})


def turn_evidence(result: HarnessResult, *, answer_chars: int) -> str:
    task = next(
        (text_from_content(message.content) for message in reversed(result.messages)
         if message.role == "user" and not is_turn_context(message)), ""
    )
    return json.dumps({
        "request": sanitize_text(task, max_chars=1000),
        "answer": sanitize_text(result.output_text, max_chars=answer_chars),
    }, ensure_ascii=False)


def printable(text: str) -> str:
    return "".join(c for c in text if unicodedata.category(c) != "Cc" or c.isspace())


class BackgroundCompletion:
    """Owns the one background task and the generation that makes a stale result worthless."""

    def __init__(self, registry: ModelRegistry) -> None:
        self.registry = registry
        self._task: asyncio.Task[None] | None = None
        self._generation = 0
        self._cancel: asyncio.Event | None = None

    def cancel(self) -> None:
        self._generation += 1
        if self._cancel is not None:
            self._cancel.set()
        if self._task is not None and not self._task.done() and not self._task.cancelling():
            self._task.cancel()

    async def stop(self) -> None:
        self.cancel()
        if self._task is not None:
            await asyncio.gather(self._task, return_exceptions=True)
            self._task = None

    async def _complete(
        self, model_id: str, system: str, evidence: str, *,
        max_output_tokens: int, max_chars: int, timeout: float, current: Callable[[], bool],
    ) -> str | None:
        """The whole reply, or None when it is stale, cut off, too long or asks for a tool."""
        chunks: list[str] = []
        size = 0
        done = False
        async with asyncio.timeout(timeout):
            async with aclosing(self.registry.stream(
                model_id,
                [Message(role="system", content=system), Message(role="user", content=evidence)],
                tools=[], max_output_tokens=max_output_tokens, reasoning_effort=_lowest_effort(model_id),
            )) as stream:
                async for event in stream:
                    if not current():
                        return None
                    if event.type == "retry" and event.retry_resets_stream:
                        chunks.clear()
                        size = 0
                        done = False
                    elif event.type == "text_delta" and event.delta:
                        size += len(event.delta)
                        if size > max_chars:
                            return None
                        chunks.append(event.delta)
                    elif event.type == "done":
                        done = True
                    elif event.type in _ABANDON_EVENTS:
                        return None
        return "".join(chunks) if done else None


def _lowest_effort(model_id: str) -> str | None:
    provider, _, name = model_id.partition(":")
    model = get_model(provider, name)
    levels = dict(model.thinking_level_map) if model is not None else {}
    return next((levels[level] for level in ("off", "minimal", "low") if levels.get(level)), None)


__all__ = ["BackgroundCompletion", "printable", "turn_evidence"]
