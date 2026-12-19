from __future__ import annotations

import json
import math
import re
from collections import Counter
from dataclasses import asdict, dataclass
from typing import Any, Dict, List, Literal, Mapping, Optional, Sequence

from core_ai.content import text_from_content
from core_ai.types import Message

from core_harness.context import CLEARED_TOOL_RESULT_MARK, COMPACTED_CONTEXT_MARK, _short, _tool_names, _tool_refs

HeapKind = Literal["message", "offload", "summary", "note"]
HEAP_NOTICE_MARK = "[context heap]"
_WORD = re.compile(r"[a-z0-9_][a-z0-9_./:-]*")
_NOTICE_NOTES = 5
_SOURCE_KINDS = ("message", "offload")


@dataclass(frozen=True)
class HeapEntry:
    id: str
    kind: HeapKind
    scope: str
    epoch: int
    turn: int
    role: str
    text: str
    tool_name: Optional[str] = None
    ref: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {key: value for key, value in asdict(self).items() if value is not None}

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> HeapEntry:
        return cls(**{key: data[key] for key in cls.__dataclass_fields__ if key in data})


@dataclass(frozen=True)
class HeapHit:
    entry: HeapEntry
    score: float


class ContextHeap:
    def __init__(self, entries: Sequence[HeapEntry] = ()) -> None:
        self._entries: List[HeapEntry] = []
        self._by_id: Dict[str, HeapEntry] = {}
        self._by_text: Dict[str, HeapEntry] = {}
        self._epoch = 0
        self.load(entries)

    def load(self, entries: Sequence[HeapEntry]) -> None:
        self._entries, self._by_id, self._by_text, self._epoch = [], {}, {}, 0
        self._remember(entries)

    def find_text(self, text: str) -> Optional[HeapEntry]:
        return self._by_text.get(text)

    def offload(self, text: str, *, scope: str, turn: int, tool_name: Optional[str] = None,
                ref: Optional[str] = None) -> HeapEntry:
        existing = self.find_text(text)
        if existing is not None:
            return existing
        entry = HeapEntry(id=self._next_id(), kind="offload", scope=scope, epoch=self.epoch, turn=turn,
                          role="tool", text=text, tool_name=tool_name, ref=ref)
        self.put([entry])
        return entry

    @property
    def entries(self) -> tuple[HeapEntry, ...]:
        return tuple(self._entries)

    @property
    def epoch(self) -> int:
        return self._epoch

    def put(self, entries: Sequence[HeapEntry]) -> None:
        self._remember(entries)

    def get(self, entry_id: str) -> Optional[HeapEntry]:
        return self._by_id.get(entry_id.strip())

    def notes(self, limit: Optional[int] = None) -> List[HeapEntry]:
        notes = [entry for entry in self._entries if entry.kind == "note"]
        return notes if limit is None else notes[-limit:]

    def note(self, text: str, *, scope: str, turn: int) -> HeapEntry:
        if not text.strip():
            raise ValueError("note text must not be empty")
        entry = HeapEntry(id=self._next_id(), kind="note", scope=scope, epoch=self.epoch, turn=turn,
                          role="note", text=text.strip())
        self.put([entry])
        return entry

    def archive(self, dropped: Sequence[Message], *, scope: str, turn: int,
                summaries: Sequence[Message] = ()) -> List[HeapEntry]:
        epoch = self.epoch + 1
        names, refs = _tool_names(dropped), _tool_refs(dropped)
        entries: List[HeapEntry] = []
        for message in dropped:
            text = message_text(message)
            if (not text or text.startswith((COMPACTED_CONTEXT_MARK, CLEARED_TOOL_RESULT_MARK))
                    or self.find_text(text) is not None):
                continue
            call_id = str(message.tool_call_id or "")
            entries.append(HeapEntry(
                id=self._next_id(len(entries)), kind="message", scope=scope, epoch=epoch, turn=turn,
                role=message.role, text=text,
                tool_name=names.get(call_id) if message.role == "tool" else None,
                ref=refs.get(call_id) if message.role == "tool" else None,
            ))
        archived = len(entries)
        entries += [
            HeapEntry(id=self._next_id(archived + index), kind="summary", scope=scope, epoch=epoch,
                      turn=turn, role=summary.role, text=text_from_content(summary.content))
            for index, summary in enumerate(summaries)
        ]
        if entries:
            self.put(entries)
        return entries

    def search(self, query: str, *, limit: int = 5, kind: Optional[HeapKind] = None) -> List[HeapHit]:
        terms = list(dict.fromkeys(_terms(query)))
        pool = [entry for entry in self._entries if kind is None or entry.kind == kind]
        if not terms or not pool:
            return []
        docs = [Counter(_terms(_searchable(entry))) for entry in pool]
        average = sum(sum(doc.values()) for doc in docs) / len(docs) or 1.0
        frequency = {term: sum(term in doc for doc in docs) for term in terms}
        hits = []
        for entry, doc in zip(pool, docs):
            length = sum(doc.values())
            score = sum(
                math.log(1 + (len(docs) - frequency[term] + 0.5) / (frequency[term] + 0.5))
                * doc[term] * 2.2 / (doc[term] + 1.2 * (0.25 + 0.75 * length / average))
                for term in terms if doc[term]
            )
            if score > 0:
                hits.append(HeapHit(entry, score + (0.5 if entry.kind == "note" else 0.0)))
        hits.sort(key=lambda hit: (-hit.score, -self._entries.index(hit.entry)))
        return hits[:limit]

    def _remember(self, entries: Sequence[HeapEntry]) -> None:
        for entry in entries:
            if entry.id in self._by_id:
                raise ValueError(f"duplicate heap entry id {entry.id}")
            self._entries.append(entry)
            self._by_id[entry.id] = entry
            self._epoch = max(self._epoch, entry.epoch)
            if entry.kind in _SOURCE_KINDS:
                self._by_text.setdefault(entry.text, entry)

    def _next_id(self, offset: int = 0) -> str:
        return f"h{len(self._entries) + offset + 1}"


def message_text(message: Message) -> str:
    text = text_from_content(message.content)
    parts = [text] if text.strip() else []
    for call in message.tool_calls or []:
        function = call.get("function") or {}
        arguments = function.get("arguments") or ""
        arguments = arguments if isinstance(arguments, str) else json.dumps(arguments, sort_keys=True)
        parts.append(f"→ {function.get('name') or 'tool'}({arguments})")
    return "\n".join(parts)


def heap_notice(entries: Sequence[HeapEntry], notes: Sequence[HeapEntry]) -> Optional[str]:
    archived = [entry for entry in entries if entry.kind == "message"]
    if not archived and not notes:
        return None
    lines = [HEAP_NOTICE_MARK]
    if archived:
        lines.append(f"Full text of the {len(archived)} dropped message(s) is archived in the context heap as "
                     f"compaction #{archived[0].epoch} ({archived[0].id}–{archived[-1].id}). "
                     "Search the heap before redoing dropped work.")
    if notes:
        lines.append("Scratch notes:")
        lines.extend(f"- [{note.id}] {_short(note.text, 240)}" for note in notes[-_NOTICE_NOTES:])
    return "\n".join(lines)


def _searchable(entry: HeapEntry) -> str:
    return " ".join(part for part in (entry.text, entry.tool_name, entry.ref) if part)


def _terms(text: str) -> List[str]:
    words = _WORD.findall(text.lower())
    pieces = [piece for word in words for piece in re.split(r"[./:-]+", word) if piece and piece != word]
    return [word for word in words + pieces if len(word) > 1]
