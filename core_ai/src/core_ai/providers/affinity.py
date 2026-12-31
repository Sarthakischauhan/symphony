"""Headers that keep one conversation on the server that already holds its prompt cache."""

from __future__ import annotations

import hashlib
from typing import Dict

_HEADERS = {"grok": "x-grok-conv-id", "openrouter": "x-session-id", "vercel": "x-session-affinity"}


def session_headers(model_id: str, session_id: str) -> Dict[str, str]:
    """The cache routing header of ``model_id``'s provider, or nothing when it routes by itself.

    The value is a digest, so a session id never leaves the machine.
    """
    header = _HEADERS.get(model_id.partition(":")[0])
    if header is None or not session_id:
        return {}
    return {header: f"symphony-{hashlib.sha256(session_id.encode()).hexdigest()[:32]}"}
