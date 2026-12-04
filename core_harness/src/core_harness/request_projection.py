"""Non-destructive projections used to keep provider requests bounded."""

from core_ai.content import normalize_content
from core_ai.types import Message

MAX_REQUEST_IMAGE_BYTES = 20 * 1024 * 1024


def project_images(messages: list[Message], limit: int = MAX_REQUEST_IMAGE_BYTES) -> list[Message]:
    latest_user = next((i for i in range(len(messages) - 1, -1, -1) if messages[i].role == "user"), None)
    active = len(messages)
    while active and messages[active - 1].role == "tool":
        active -= 1
    images = []
    total = 0
    for i, message in enumerate(messages):
        if not isinstance(message.content, list):
            continue
        for j, part in enumerate(message.content):
            if not isinstance(part, dict):
                continue
            normalized = normalize_content([part])
            if len(normalized) != 1 or normalized[0].get("type") != "image":
                continue
            image = normalized[0]
            data = image.get("data") or image.get("url")
            if not isinstance(data, str) or (not image.get("data") and not data.lower().startswith("data:")):
                continue
            size = len(data.encode("utf-8"))
            total += size
            if i != latest_user and i < active:
                images.append((i, j, size))
    replacements: dict[int, set[int]] = {}
    for i, j, size in images:
        if total <= limit:
            break
        replacements.setdefault(i, set()).add(j)
        total -= size
    if not replacements:
        return messages
    result = list(messages)
    for i, indices in replacements.items():
        parts = [{"type": "text", "text": "[Image omitted from request due to image byte budget; original retained.]"}
                 if j in indices else part for j, part in enumerate(messages[i].content)]
        result[i] = messages[i].model_copy(update={"content": parts})
    return result


_OMITTED = "[Earlier context omitted due to request size.]"
_TRUNCATED = "\n[Content truncated due to request size.]"
_MEDIA_OMITTED = {"type": "text", "text": "[Media omitted due to request size.]"}


def _shrink_text(text: str, floor: int) -> str:
    if len(text) <= floor:
        return text
    return text[:max(floor, len(text) // 2)] + _TRUNCATED


def _shrink_content(content, *, floor: int, drop_media: bool):
    if isinstance(content, str):
        shrunk = _shrink_text(content, floor)
        return shrunk if shrunk != content else None
    if not isinstance(content, list):
        return None
    parts = []
    changed = False
    for part in content:
        if not isinstance(part, dict):
            parts.append(part)
            continue
        kind = part.get("type")
        text = part.get("text")
        if kind in ("text", "input_text") and isinstance(text, str) and len(text) > floor:
            parts.append({**part, "text": _shrink_text(text, floor)})
            changed = True
        elif drop_media and kind in ("image", "image_url", "input_image"):
            parts.append(_MEDIA_OMITTED)
            changed = True
        else:
            parts.append(part)
    return parts if changed else None


def reduce_request(messages: list[Message]) -> list[Message] | None:
    """Shrink one request that a provider rejected for size. History is not modified.

    The first pass drops the oldest complete exchange. Later passes halve tool
    text, then assistant text, then older media. The latest user message stays
    intact. Media in the newest trailing tool batch stays too; its text can shrink.
    """
    if not messages:
        return None
    users = [i for i, message in enumerate(messages) if message.role == "user" and message.content != _OMITTED]
    spans = [(a, b) for a, b in zip(users, users[1:]) if b > a + 1]
    if spans:
        start, end = spans[0]
        result = list(messages)
        result[start:end] = [Message(role="user", content=_OMITTED)]
        return result
    active = len(messages)
    while active and messages[active - 1].role == "tool":
        active -= 1
    latest_user = users[-1] if users else None
    result = list(messages)
    for role, floor in (("tool", 1024), ("assistant", 1024), ("tool", 256), ("assistant", 256)):
        changed = _replace_shrunk(result, role=role, floor=floor, drop_media=False, skip={latest_user})
        if changed:
            return result
    changed = _replace_shrunk(result, role="tool", floor=256, drop_media=True, skip=set(range(active, len(result))))
    if changed:
        return result
    changed = _replace_shrunk(result, role="assistant", floor=256, drop_media=True, skip={latest_user})
    return result if changed else None


def _replace_shrunk(messages, *, role, floor, drop_media, skip):
    changed = False
    for i, message in enumerate(messages):
        if message.role != role or i in skip:
            continue
        shrunk = _shrink_content(message.content, floor=floor, drop_media=drop_media)
        if shrunk is not None:
            messages[i] = message.model_copy(update={"content": shrunk})
            changed = True
    return changed
