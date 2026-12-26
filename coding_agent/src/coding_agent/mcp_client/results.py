"""Turn an MCP ``CallToolResult`` into content the model can read."""

from __future__ import annotations

import base64
import json
from typing import Any, List, Union

import mcp_types as types
from core_ai.content import image_part

ToolOutput = Union[str, List[dict[str, Any]]]

# Images larger than this are described instead of sent; providers reject
# huge inline images and they cost a lot of context.
MAX_IMAGE_BYTES = 5_000_000
_IMAGE_TYPES = {"image/png", "image/jpeg", "image/gif", "image/webp"}


def _clip(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[:limit].rstrip() + f"\n… output truncated ({len(text):,} chars, showing {limit:,})"


def _resource_text(resource: types.TextResourceContents | types.BlobResourceContents) -> str:
    uri = str(resource.uri or "")
    if isinstance(resource, types.TextResourceContents):
        return f"[resource {uri}]\n{resource.text}" if uri else resource.text
    blob = resource.blob or ""
    mime = resource.mime_type or "application/octet-stream"
    size = len(base64.b64decode(blob, validate=False)) if blob else 0
    return f"[resource {uri}: {mime}, {size:,} bytes of binary data not shown]"


def convert_result(result: types.CallToolResult, *, max_chars: int) -> tuple[ToolOutput, bool]:
    """Return ``(content, is_error)``.

    Text parts join into one string. Images become image parts, so the result
    is multimodal only when the server sent an image. ``structured_content``
    is used when the server sent no text.
    """
    texts: List[str] = []
    images: List[dict[str, Any]] = []
    for part in result.content or []:
        if isinstance(part, types.TextContent):
            texts.append(part.text)
        elif isinstance(part, types.ImageContent):
            size = len(part.data) * 3 // 4
            if part.mime_type in _IMAGE_TYPES and size <= MAX_IMAGE_BYTES:
                images.append(image_part(media_type=part.mime_type, data=part.data))
            else:
                texts.append(f"[image: {part.mime_type}, {size:,} bytes not shown]")
        elif isinstance(part, types.AudioContent):
            texts.append(f"[audio: {part.mime_type}, {len(part.data) * 3 // 4:,} bytes not shown]")
        elif isinstance(part, types.EmbeddedResource):
            texts.append(_resource_text(part.resource))
        elif isinstance(part, types.ResourceLink):
            label = part.title or part.name
            detail = f" — {part.description}" if part.description else ""
            texts.append(f"[resource link {label}: {part.uri}{detail}]")
        else:
            texts.append(json.dumps(part.model_dump(mode="json", by_alias=True, exclude_none=True)))
    if not texts and result.structured_content is not None:
        texts.append(json.dumps(result.structured_content, indent=2, ensure_ascii=False))
    text = _clip("\n".join(t for t in texts if t).strip(), max_chars)
    is_error = bool(result.is_error)
    if not images:
        return (text or ("(no output)" if not is_error else "tool reported an error with no detail")), is_error
    parts: List[dict[str, Any]] = []
    if text:
        parts.append({"type": "text", "text": text})
    parts.extend(images)
    return parts, is_error
