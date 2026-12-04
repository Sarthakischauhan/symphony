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


def reduce_request(messages: list[Message]) -> list[Message] | None:
    """Remove complete old exchanges, then shorten tool text; preserve user input and active media."""
    users = [i for i, m in enumerate(messages) if m.role == "user"]
    marker = "[Earlier assistant and tool context omitted due to request size.]"
    spans = [(a, b) for a, b in zip(users, users[1:]) if messages[a + 1:b]
             and all(m.role in ("assistant", "tool") for m in messages[a + 1:b])
             and not (b == a + 2 and messages[a + 1].content == marker)]
    if spans:
        result = list(messages)
        for a, b in reversed(spans):
            result[a + 1:b] = [Message(role="assistant", content=marker)] if (a, b) == spans[0] else []
        return result
    result = list(messages)
    active = len(messages)
    while active and messages[active - 1].role == "tool":
        active -= 1
    for i, m in enumerate(messages):
        if m.role != "tool":
            continue
        content = m.content
        if isinstance(content, str) and len(content) > 1024:
            result[i] = m.model_copy(update={"content": content[:max(512, len(content) // 2)] + "\n[Tool result truncated due to request size.]"})
        elif isinstance(content, list):
            parts = []
            for part in content:
                if isinstance(part, dict) and part.get("type") in ("text", "input_text") and isinstance(part.get("text"), str) and len(part["text"]) > 1024:
                    text = part["text"]
                    parts.append({**part, "text": text[:max(512, len(text) // 2)] + "\n[Tool result truncated due to request size.]"})
                elif isinstance(part, dict) and part.get("type") in ("image", "image_url", "input_image") and i < active:
                    parts.append({"type": "text", "text": "[Tool media omitted due to request size.]"})
                else:
                    parts.append(part)
            if parts != content:
                result[i] = m.model_copy(update={"content": parts})
    return result if any(a is not b for a, b in zip(result, messages)) else None
