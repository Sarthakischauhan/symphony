from __future__ import annotations

import base64
import re
from typing import Any, Dict, Optional

from core_ai.image_size import image_dimensions as image_dimensions

IMAGE_MIME_BY_SUFFIX = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".bmp": "image/bmp",
    ".tif": "image/tiff",
    ".tiff": "image/tiff",
}
_DATA_URL_RE = re.compile(
    r"^data:(?P<media>image/[A-Za-z0-9.+-]+);base64,(?P<data>[A-Za-z0-9+/=\s]+)$",
    re.IGNORECASE,
)
_MAGIC_TYPES: tuple[tuple[bytes, str], ...] = (
    (b"\x89PNG\r\n\x1a\n", "image/png"),
    (b"\xff\xd8\xff", "image/jpeg"),
    (b"GIF87a", "image/gif"),
    (b"GIF89a", "image/gif"),
    (b"BM", "image/bmp"),
)

ContentPart = Dict[str, Any]


def image_part(
    *,
    media_type: str,
    data: Optional[str] = None,
    url: Optional[str] = None,
    filename: Optional[str] = None,
) -> ContentPart:
    part: ContentPart = {"type": "image", "media_type": media_type}
    if data:
        part["data"] = data
    if url:
        part["url"] = url
    if filename:
        part["filename"] = filename
    return part


def image_part_from_bytes(
    payload: bytes,
    *,
    media_type: str,
    filename: Optional[str] = None,
) -> ContentPart:
    return image_part(
        media_type=media_type,
        data=base64.b64encode(payload).decode("ascii"),
        filename=filename,
    )


def sniff_image_media_type(data: bytes, *, filename: str = "") -> Optional[str]:
    name = filename.rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
    suffix = ""
    if "." in name:
        suffix = "." + name.rsplit(".", 1)[-1].lower()
    if suffix in IMAGE_MIME_BY_SUFFIX:
        return IMAGE_MIME_BY_SUFFIX[suffix]
    if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return "image/webp"
    if data[:4] in {b"II*\x00", b"MM\x00*"}:
        return "image/tiff"
    for magic, media_type in _MAGIC_TYPES:
        if data.startswith(magic):
            return media_type
    return None


def parse_data_url(value: str) -> Optional[tuple[str, str]]:
    match = _DATA_URL_RE.match(value.strip())
    if match is None:
        return None
    data = re.sub(r"\s+", "", match.group("data"))
    return match.group("media").lower(), data
