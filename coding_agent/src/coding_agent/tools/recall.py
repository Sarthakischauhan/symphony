from __future__ import annotations

from pathlib import Path
from typing import Literal, Optional

from pydantic import Field

from coding_agent.tools.base import ToolArgsModel, WorkspaceTool
from core_harness import ContextHeap, HeapEntry

_SNIPPET_CHARS = 280
_NOTE_SCOPE = "note"


class RecallArgs(ToolArgsModel):
    action: Literal["search", "get", "note"] = Field(..., description=(
        "search: find archived context by keywords. get: read one entry in full by id. "
        "note: save a scratch note that survives compaction."
    ))
    query: str = Field("", description=(
        "Keywords for search, e.g. 'pytest failure auth_test' or a path like 'src/loop.py'."
    ))
    id: str = Field("", description="Entry id from a search hit or the heap notice, e.g. 'h12'. Required for get.")
    text: str = Field("", description=(
        "Note text for note: a decision, a finding, or a plan step to keep after compaction. Never secrets."
    ))
    kind: Optional[Literal["message", "offload", "summary", "note"]] = Field(None, description=(
        "Restrict search to one kind of entry. Omit to search everything."
    ))
    limit: int = Field(5, ge=1, le=20, description="Maximum search hits (1-20).")


class RecallTool(WorkspaceTool):
    name = "recall"
    description = (
        "Search and read the context heap: full tool results that were offloaded from your context (their "
        "stubs say 'tool result cleared: h<id>'), turns that compaction removed, every compaction summary, and "
        "your scratch notes. Read an offloaded result with action=get and its id instead of re-running the "
        "call; search before re-reading files or re-running commands you already ran. Use action=note "
        "to save a short finding, decision, or plan step that must survive the next compaction; recent notes "
        "are repeated in every compaction summary."
    )
    args_model = RecallArgs

    def __init__(self, workspace: str | Path, *, heap: ContextHeap | None = None) -> None:
        self.heap = heap
        super().__init__(workspace)

    def run(self, action: str, query: str = "", id: str = "", text: str = "",
            kind: Optional[str] = None, limit: int = 5) -> str:
        if self.heap is None:
            return "error: the context heap is not enabled for this session"
        if action == "note":
            try:
                entry = self.heap.note(text, scope=_NOTE_SCOPE, turn=self.heap.epoch)
            except ValueError as exc:
                return f"error: {exc}"
            return f"saved note {entry.id}"
        if action == "get":
            entry = self.heap.get(id)
            return render_entry(entry, full=True) if entry else f"error: no heap entry {id!r}"
        if not query.strip():
            return "error: search needs a query"
        hits = self.heap.search(query, limit=limit, kind=kind)
        if not hits:
            return f"no heap entries match {query!r} ({len(self.heap.entries)} archived)"
        return "\n\n".join(render_entry(hit.entry) for hit in hits)


def render_entry(entry: HeapEntry, *, full: bool = False) -> str:
    label = entry.kind if entry.kind not in ("message", "offload") else (
        f"tool[{entry.tool_name}]" if entry.tool_name else entry.role)
    origin = {"note": "note", "offload": "offloaded"}.get(entry.kind, f"compaction #{entry.epoch}")
    ref = f" {entry.ref}" if entry.ref else ""
    body = entry.text if full else _snippet(entry.text)
    return f"[{entry.id}] {origin} · {label}{ref}\n{body}"


def _snippet(text: str) -> str:
    flat = " ".join(text.split())
    return flat if len(flat) <= _SNIPPET_CHARS else flat[: _SNIPPET_CHARS - 1] + "…"
