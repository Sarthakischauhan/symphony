from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import List, Optional, Sequence

from coding_agent.addons.persistence.files import safe_path
from core_harness import ContextHeap, HeapEntry

logger = logging.getLogger(__name__)

HEAP_FILE = "heap.jsonl"


class JsonlContextHeap(ContextHeap):
    def __init__(self, session_dir: Optional[Path] = None) -> None:
        super().__init__()
        self.path: Optional[Path] = None
        self.bind(session_dir)

    def bind(self, session_dir: Optional[Path]) -> None:
        path = safe_path(session_dir, HEAP_FILE) if session_dir is not None else None
        if path == self.path and path is not None:
            return
        entries = read_heap(path) if path is not None else []
        self.load(entries)
        self.path = path

    def put(self, entries: Sequence[HeapEntry]) -> None:
        super().put(entries)
        if self.path is None or not entries:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as handle:
            handle.writelines(json.dumps(entry.to_dict(), ensure_ascii=False) + "\n" for entry in entries)


def read_heap(path: Path) -> List[HeapEntry]:
    if not path.is_file():
        return []
    entries: List[HeapEntry] = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            entries.append(HeapEntry.from_dict(json.loads(line)))
        except (json.JSONDecodeError, TypeError) as exc:
            logger.warning("skipping unreadable heap entry %s:%d: %s", path, number, exc)
    return entries


__all__ = ["HEAP_FILE", "JsonlContextHeap", "read_heap"]
