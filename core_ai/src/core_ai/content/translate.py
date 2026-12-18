from __future__ import annotations

from typing import TYPE_CHECKING, Any, Dict, List, Optional

from core_ai.content.images import ContentPart, parse_data_url
from core_ai.content.parts import normalize_content

if TYPE_CHECKING:
    from core_ai.types import Content


def to_openai_chat_content(content: Optional[Content]) -> Content:
    if isinstance(content, str) or content is None:
        return content or ""
    parts: List[ContentPart] = []
    for part in normalize_content(content):
        if part["type"] == "text":
            parts.append({"type": "text", "text": part.get("text") or ""})
            continue
        url = _openai_image_url(part)
        if url:
            parts.append({"type": "image_url", "image_url": {"url": url}})
    return parts


def to_openai_responses_content(
    content: Optional[Content],
    *,
    role: str = "user",
    typed_parts: bool = False,
) -> Content:
    text_type = "output_text" if role == "assistant" else "input_text"
    if isinstance(content, str) or content is None:
        text = content or ""
        if typed_parts:
            return [{"type": text_type, "text": text}] if text else []
        return text
    parts: List[ContentPart] = []
    for part in normalize_content(content):
        if part["type"] == "text":
            parts.append({"type": text_type, "text": part.get("text") or ""})
            continue
        url = _openai_image_url(part)
        if url:
            parts.append({"type": "input_image", "image_url": url})
    return parts


def to_anthropic_blocks(content: Optional[Content]) -> List[ContentPart]:
    blocks: List[ContentPart] = []
    for part in normalize_content(content):
        if part["type"] == "text":
            text = part.get("text") or ""
            if text:
                blocks.append({"type": "text", "text": text})
            continue
        source = _anthropic_image_source(part)
        if source is not None:
            blocks.append({"type": "image", "source": source})
    return blocks


def to_gemini_parts(content: Optional[Content]) -> List[ContentPart]:
    parts: List[ContentPart] = []
    for part in normalize_content(content):
        if part["type"] == "text":
            text = part.get("text") or ""
            if text:
                parts.append({"text": text})
            continue
        media_type = str(part.get("media_type") or "image/png")
        data = part.get("data")
        url = str(part.get("url") or "")
        if data:
            parts.append({"inlineData": {"mimeType": media_type, "data": data}})
        elif url.startswith(("http://", "https://")):
            parts.append({"fileData": {"mimeType": media_type, "fileUri": url}})
        elif url:
            parsed = parse_data_url(url)
            if parsed is not None:
                parts.append(
                    {
                        "inlineData": {
                            "mimeType": parsed[0],
                            "data": parsed[1],
                        }
                    }
                )
    return parts


def _openai_image_url(part: Dict[str, Any]) -> Optional[str]:
    data = part.get("data")
    media_type = str(part.get("media_type") or "image/png")
    if data:
        return f"data:{media_type};base64,{data}"
    url = str(part.get("url") or "")
    return url or None


def _anthropic_image_source(part: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    data = part.get("data")
    media_type = str(part.get("media_type") or "image/png")
    if data:
        return {"type": "base64", "media_type": media_type, "data": data}
    url = str(part.get("url") or "")
    if url.startswith(("http://", "https://")):
        return {"type": "url", "url": url}
    parsed = parse_data_url(url) if url else None
    if parsed is not None:
        return {"type": "base64", "media_type": parsed[0], "data": parsed[1]}
    return None
