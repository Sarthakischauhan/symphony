from __future__ import annotations

import json
from typing import Optional

from core_harness import ControlPlaneEvent


def encode_sse(event: ControlPlaneEvent, *, event_id: Optional[str] = None) -> str:
    run_id, seq = event.payload.get("run_id"), event.payload.get("seq")
    event_id = event_id or (f"{run_id}:{seq}" if run_id is not None and seq is not None else None)
    id_line = f"id: {event_id}\n" if event_id else ""
    return f"{id_line}event: {event.event_type}\ndata: {json.dumps(event.model_dump(), ensure_ascii=False)}\n\n"


def parse_last_event_id(value: Optional[str], run_id: str) -> int:
    event_run_id, separator, ordinal = (value or "").rpartition(":")
    if not separator or event_run_id != run_id:
        return 0
    try:
        return max(int(ordinal), 0)
    except ValueError:
        return 0
