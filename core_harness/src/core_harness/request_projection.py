"""Non-destructive projections used to keep provider requests bounded."""

from core_ai.content import normalize_content
from core_ai.types import Message

MAX_REQUEST_IMAGE_BYTES = 20 * 1024 * 1024
_OMITTED = "[Earlier context omitted due to request size.]"
_TRUNCATED = "\n[Content truncated due to request size.]"
_IMAGE_NOTE = {"type": "text", "text": "[Image omitted from request due to image byte budget; original retained.]"}
_MEDIA_NOTE = {"type": "text", "text": "[Media omitted due to request size.]"}


def _image_data(part):
    if not isinstance(part, dict):
        return None
    normalized = normalize_content([part])
    if len(normalized) != 1 or normalized[0].get("type") != "image":
        return None
    image = normalized[0]
    data = image.get("data") or image.get("url")
    if isinstance(data, str) and (image.get("data") or data.lower().startswith("data:")):
        return data
    return None


def project_images(messages: list[Message], limit: int = MAX_REQUEST_IMAGE_BYTES) -> list[Message]:
    """Drop oldest inline images until the request is under the byte budget."""
    latest_user = next((i for i in range(len(messages) - 1, -1, -1) if messages[i].role == "user"), None)
    tail = next((i for i in range(len(messages) - 1, -1, -1) if messages[i].role != "tool"), -1) + 1
    sized = [
        (i, j, len(data.encode("utf-8")))
        for i, message in enumerate(messages) if isinstance(message.content, list)
        for j, part in enumerate(message.content)
        if (data := _image_data(part)) is not None
    ]
    total = sum(size for _, _, size in sized)
    drop = set()
    for i, j, size in sized:
        if total <= limit:
            break
        if i != latest_user and i < tail:
            drop.add((i, j))
            total -= size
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


def _shrink(content, floor: int, drop_media: bool):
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


def reduce_request(messages: list[Message]) -> list[Message] | None:
    """Return one smaller request. Stored history is not changed.

    Drop the oldest exchange first. Then halve long tool text, then assistant
    text, then older media. The latest user message stays. Media in the newest
    tool batch stays.
    """
    users = [i for i, message in enumerate(messages) if message.role == "user" and message.content != _OMITTED]
    spans = [(a, b) for a, b in zip(users, users[1:]) if b > a + 1]
    if spans:
        start, end = spans[0]
        return [Message(role="user", content=_OMITTED), *messages[end:]]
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
