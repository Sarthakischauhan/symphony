from __future__ import annotations

from typing import Any

from core_ai.content import text_from_content
from core_ai.types import Message

from core_harness.context import COMPACTED_CONTEXT_MARK, is_turn_context

MAX_REQUEST_IMAGE_BYTES = 20 * 1024 * 1024
_OMITTED = "[Earlier context omitted due to request size.]"
_TRUNCATED = "\n[Content truncated due to request size.]"
_IMAGE_NOTE = {"type": "text", "text": "[Image omitted from request due to image byte budget; original retained.]"}
_MEDIA_NOTE = {"type": "text", "text": "[Media omitted due to request size.]"}


def project_images(messages: list[Message], limit: int = MAX_REQUEST_IMAGE_BYTES) -> list[Message]:
    """Leave out the oldest images of a request that is over ``limit``.

    They go half a limit at a time, so the start of the prompt changes once and then
    stays the same for many requests, which keeps it in the prompt cache.
    """
    latest_user = next((i for i in range(len(messages) - 1, -1, -1) if messages[i].role == "user"
                        and not is_turn_context(messages[i])), None)
    tail = next((i for i in range(len(messages) - 1, -1, -1) if messages[i].role != "tool"), -1) + 1
    sized = [
        (i, j, _image_bytes(data))
        for i, message in enumerate(messages) if isinstance(message.content, list)
        for j, part in enumerate(message.content)
        if (data := _image_data(part)) is not None
    ]
    step = max(limit // 2, 1)
    excess = -(-max(sum(size for _, _, size in sized) - limit, 0) // step) * step
    drop = set()
    for i, j, size in sized:
        if excess <= 0:
            break
        if i != latest_user and i < tail:
            drop.add((i, j))
            excess -= size
    if not drop:
        return messages
    result = list(messages)
    for i, message in enumerate(messages):
        if i not in {index for index, _ in drop}:
            continue
        result[i] = message.model_copy(update={"content": [
            _IMAGE_NOTE if (i, j) in drop else part for j, part in enumerate(message.content)
        ]})
    return result


def reduce_request(messages: list[Message]) -> list[Message] | None:
    users = [i for i, message in enumerate(messages) if message.role == "user" and message.content != _OMITTED
             and not is_turn_context(message)]
    task = users[0] if users else 0
    for start, end in zip(users, users[1:]):
        older = [message for message in messages[start + 1:end] if not _is_kept(message)]
        if older:
            kept = [message for i, message in enumerate(messages[:end]) if i == task or _is_kept(message)]
            kept = [message for message in kept if message.content != _OMITTED]
            return [*kept, Message(role="user", content=_OMITTED), *messages[end:]]
    tail = len(messages)
    while tail and messages[tail - 1].role == "tool":
        tail -= 1
    latest = {users[-1]} if users else set()
    steps = (
        ("tool", 1024, False, latest),
        ("assistant", 1024, False, latest),
        ("tool", 256, False, latest),
        ("assistant", 256, False, latest),
        ("tool", 256, True, set(range(tail, len(messages)))),
        ("assistant", 256, True, latest),
    )
    for role, floor, drop_media, skip in steps:
        result = list(messages)
        changed = False
        for i, message in enumerate(messages):
            if message.role != role or i in skip:
                continue
            shrunk = _shrink(message.content, floor, drop_media)
            if shrunk is not None:
                result[i] = message.model_copy(update={"content": shrunk})
                changed = True
        if changed:
            return result
    return None


def _is_kept(message: Message) -> bool:
    return message.role == "system" or message.content == _OMITTED or (
        message.role == "user" and text_from_content(message.content).startswith(COMPACTED_CONTEXT_MARK))


def _image_data(part: Any) -> str | None:
    if not isinstance(part, dict) or part.get("type") not in {"image", "image_url", "input_image"}:
        return None
    data = part.get("data")
    if isinstance(data, str) and data:
        return data
    url = part.get("url")
    nested = part.get("image_url")
    if isinstance(nested, dict):
        url = nested.get("url") or url
    elif isinstance(nested, str) and nested:
        url = nested
    if isinstance(url, str) and url.lower().startswith("data:"):
        return url
    return None


def _image_bytes(data: str) -> int:
    payload = data.split(",", 1)[1] if data.lower().startswith("data:") and "," in data else data
    return (len(payload) * 3) // 4 if payload else len(data.encode("utf-8"))


def _shrink(content: Any, floor: int, drop_media: bool) -> Any:
    if isinstance(content, str):
        return content[:max(floor, len(content) // 2)] + _TRUNCATED if len(content) > floor else None
    if not isinstance(content, list):
        return None
    parts = []
    changed = False
    for part in content:
        text = part.get("text") if isinstance(part, dict) else None
        kind = part.get("type") if isinstance(part, dict) else None
        if kind in ("text", "input_text") and isinstance(text, str) and len(text) > floor:
            parts.append({**part, "text": text[:max(floor, len(text) // 2)] + _TRUNCATED})
            changed = True
        elif drop_media and kind in ("image", "image_url", "input_image"):
            parts.append(_MEDIA_NOTE)
            changed = True
        else:
            parts.append(part)
    return parts if changed else None
