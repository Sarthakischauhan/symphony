from __future__ import annotations

from typing import TYPE_CHECKING, Any, Dict, Iterable, List, Optional, Sequence
from urllib.parse import unquote, urlparse

from core_ai.content.images import ContentPart, image_part, parse_data_url

if TYPE_CHECKING:
    from core_ai.types import Content


def text_from_content(content: Optional[Content]) -> str:
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    chunks: List[str] = []
    for part in _iter_parts(content):
        kind = _part_type(part)
        if kind == "text":
            text = str(part.get("text") or "")
            if text:
                chunks.append(text)
        elif kind == "image":
            chunks.append(f"[image:{_image_filename(part)}]")
    return "\n".join(chunks)


def normalize_content(content: Optional[Content]) -> List[ContentPart]:
    if content is None or content == "":
        return []
    if isinstance(content, str):
        return [{"type": "text", "text": content}]
    parts: List[ContentPart] = []
    for item in content:
        part = _normalize_part(item)
        if part is not None:
            parts.append(part)
    return parts


def split_text_and_images(content: Optional[Content]) -> tuple[str, List[ContentPart]]:
    if content is None:
        return "", []
    if isinstance(content, str):
        return content, []
    texts: List[str] = []
    images: List[ContentPart] = []
    for part in normalize_content(content):
        if part["type"] == "text":
            text = str(part.get("text") or "")
            if text:
                texts.append(text)
        elif part["type"] == "image":
            images.append(part)
    text = "\n".join(texts)
    if not text and images:
        text = text_from_content(images)
    return text, images


def _iter_parts(content: Sequence[Any]) -> Iterable[Dict[str, Any]]:
    for item in content:
        if isinstance(item, dict):
            yield item


def _part_type(part: Dict[str, Any]) -> str:
    declared = str(part.get("type") or "")
    if declared in {"text", "input_text", "output_text"}:
        return "text"
    if declared in {"image", "image_url", "input_image"}:
        return "image"
    if "inlineData" in part or "fileData" in part or "source" in part:
        return "image"
    if "text" in part:
        return "text"
    return declared or "unknown"


def _normalize_part(item: Any) -> Optional[ContentPart]:
    if not isinstance(item, dict):
        if item is None or item == "":
            return None
        return {"type": "text", "text": str(item)}

    kind = _part_type(item)
    if kind == "text":
        text = item.get("text")
        return {"type": "text", "text": "" if text is None else str(text)}
    if kind != "image":
        return None
    return _normalize_image_part(item)


def _normalize_image_part(item: Dict[str, Any]) -> Optional[ContentPart]:
    media_type, data, url = _extract_image_source(item)
    if isinstance(url, str):
        parsed = parse_data_url(url)
        if parsed is not None:
            media_type = media_type or parsed[0]
            data = data or parsed[1]
            url = None
    filename = item.get("filename") or item.get("name")
    part = image_part(
        media_type=media_type or "image/png",
        data=str(data) if data else None,
        url=str(url) if url else None,
        filename=str(filename) if filename else None,
    )
    if "data" not in part and "url" not in part:
        return None
    return part


def _extract_image_source(item: Dict[str, Any]) -> tuple[str, Any, Any]:
    media_type = str(item.get("media_type") or item.get("mime_type") or "")
    data = item.get("data")
    url = item.get("url")

    nested = item.get("image_url")
    if isinstance(nested, dict):
        url = nested.get("url") or url
    elif isinstance(nested, str) and nested:
        url = nested

    source = item.get("source")
    if isinstance(source, dict):
        media_type = str(source.get("media_type") or media_type)
        if source.get("type") == "base64" and source.get("data"):
            data = source.get("data")
        elif source.get("url"):
            url = source.get("url")

    inline = item.get("inlineData") or item.get("inline_data")
    if isinstance(inline, dict):
        media_type = str(inline.get("mimeType") or inline.get("mime_type") or media_type)
        data = inline.get("data") or data

    file_data = item.get("fileData") or item.get("file_data")
    if isinstance(file_data, dict):
        media_type = str(file_data.get("mimeType") or file_data.get("mime_type") or media_type)
        url = file_data.get("fileUri") or file_data.get("file_uri") or url

    return media_type, data, url


def _image_filename(part: Dict[str, Any]) -> str:
    name = part.get("filename")
    if name:
        return str(name)
    url = str(part.get("url") or "")
    if url:
        path = unquote(urlparse(url).path)
        leaf = path.rsplit("/", 1)[-1]
        if leaf:
            return leaf
    media = str(part.get("media_type") or "image")
    suffix = media.split("/", 1)[-1] or "png"
    return f"image.{suffix}"
