"""Shared session artifact tool helpers."""
from __future__ import annotations

import base64
import binascii
from typing import Any

from coding_agent.addons.artifacts.capture import MAX_FILE_BYTES, ArtifactError, Snapshot, _check_text, image_mime
from coding_agent.addons.artifacts.kinds import ArtifactKind, TEXT_MIME_TYPES
from coding_agent.tools.base import WorkspaceTool


class ArtifactTool(WorkspaceTool):
    addon: Any = None

    def context(self):
        if self.addon is None or self.addon.owner is None or not self.addon.owner.session_id:
            raise ValueError("session artifact storage is unavailable")
        return self.addon.store, self.addon.owner, self.addon.owner.session_id

    @staticmethod
    def capture(kind, title, content, source):
        kind = ArtifactKind(kind)
        if kind == ArtifactKind.IMAGE:
            try:
                payload = base64.b64decode(content, validate=True)
            except (ValueError, binascii.Error) as exc:
                raise ArtifactError("invalid base64 image") from exc
            # Sniff the bytes, not a user-supplied suffix.
            mime = image_mime(payload, "image")
            extension = {"image/png": "png", "image/jpeg": "jpg", "image/webp": "webp", "image/gif": "gif", "image/svg+xml": "svg"}[mime]
        else:
            payload = content.encode("utf-8")
            _check_text(kind, payload, title)
            mime = TEXT_MIME_TYPES[kind]
            extension = kind.value
        if len(payload) > MAX_FILE_BYTES:
            raise ValueError("artifact content exceeds 20 MiB")
        entry = f"artifact.{extension}"
        return Snapshot(kind, source, title, entry, mime, ((entry, payload),))
