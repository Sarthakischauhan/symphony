from __future__ import annotations

from typing import TYPE_CHECKING, Optional

from core_ai.content.parts import normalize_content

if TYPE_CHECKING:
    from core_ai.types import Content

IMAGE_TOKEN_ESTIMATE = 768


def estimate_content_tokens(content: Optional[Content]) -> int:
    if content is None:
        return 0
    if isinstance(content, str):
        return _text_tokens(content)
    total = 0
    for part in normalize_content(content):
        if part["type"] == "image":
            total += IMAGE_TOKEN_ESTIMATE
        else:
            total += _text_tokens(str(part.get("text") or ""))
    return total


def _text_tokens(text: str) -> int:
    if not text:
        return 0
    return max(1, (len(text) + 3) // 4)
