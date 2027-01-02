"""Widget fields every host adds to harness events (protocol 3).

The harness emits tool, approval and subagent events. Hosts (the stdio
protocol and the TUI) pass each one through :class:`EventFields`, which adds
fields derived from data Symphony already owns, keeping every existing key:

- ``tool_execution_started``: ``call_id``, ``parent_call_id``
- ``tool_execution_output``: ``call_id``, ``stream``, ``parent_call_id``
- ``tool_execution_completed``: ``call_id``, ``exit_code``, ``summary``,
  ``search_results``, ``parent_call_id``
- ``agent_spawned``: ``parent_call_id`` (the spawning call)
- a child's ``turn_started`` is followed by one ``subagent_step`` event

``parent_call_id`` is the ``tool_call_id`` of the ``spawn_agent`` call that
started the emitting child (from ``agent_spawned.tool_call_id``); top-level
events carry ``null``.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING

from coding_agent.runtime.tool_summary import summarize
from coding_agent.tools.base import BoundedCallMap
from coding_agent.tools.bash import BashTool
from coding_agent.tools.patch import PatchTool
from coding_agent.tools.read_file import ReadFileTool
from coding_agent.tools.search import SearchHit, SearchTool

if TYPE_CHECKING:
    from coding_agent.agent import CodingAgent

Payload = dict[str, object]

SUBAGENT_STEP = "subagent_step"


def _str(payload: Mapping[str, object], key: str) -> str:
    value = payload.get(key)
    return value if isinstance(value, str) else ""


class EventFields:

    def __init__(self) -> None:
        self.exit_codes: dict[str, int] = BoundedCallMap()
        self.start_lines: dict[str, int] = BoundedCallMap()
        self.read_start_lines: dict[str, int] = BoundedCallMap()
        self.search_hits: dict[str, list[SearchHit]] = BoundedCallMap()
        self._arguments: dict[str, Mapping[str, object]] = BoundedCallMap(512)
        self._spawns: dict[str, tuple[str, str]] = BoundedCallMap(256)
        self._call_parents: dict[str, str | None] = BoundedCallMap(512)

    def bind(self, agent: CodingAgent) -> None:
        for tool in agent.tools:
            if isinstance(tool, BashTool):
                self.exit_codes = tool.exit_codes
            elif isinstance(tool, PatchTool):
                self.start_lines = tool.start_lines
            elif isinstance(tool, ReadFileTool):
                self.read_start_lines = tool.start_lines
            elif isinstance(tool, SearchTool):
                self.search_hits = tool.hits

    def apply(self, event_type: str, payload: Mapping[str, object]) -> list[tuple[str, Payload]]:
        out: Payload = dict(payload)
        agent_id = _str(payload, "agent_id")
        spawn = self._spawns.get(agent_id) if _str(payload, "parent_id") else None
        parent_call_id = spawn[0] if spawn is not None else None
        call_id = _str(payload, "tool_call_id")
        if event_type == "agent_spawned":
            child_id = _str(payload, "child_id")
            if child_id and call_id:
                self._spawns[child_id] = (call_id, _str(payload, "session_id"))
            out["parent_call_id"] = call_id or None
            return [(event_type, out)]
        if event_type in {"agent_completed", "agent_failed"}:
            child_id = _str(payload, "child_id")
            if child_id:
                self._spawns.pop(child_id, None)
            return [(event_type, out)]
        if event_type == "tool_execution_started":
            arguments = payload.get("arguments")
            if isinstance(arguments, Mapping):
                self._arguments[call_id] = arguments
            self._call_parents[call_id] = parent_call_id
            out["call_id"] = call_id
        elif event_type == "tool_execution_output":
            out["call_id"] = call_id
            out.setdefault("stream", "stdout")
            out["parent_call_id"] = self._call_parents.get(call_id)
            return [(event_type, out)]
        elif event_type == "tool_execution_failed":
            self._arguments.pop(call_id, None)
            self._call_parents.pop(call_id, None)
            out["call_id"] = call_id
        elif event_type == "tool_execution_completed":
            out["call_id"] = call_id
            metadata = payload.get("metadata")
            meta = metadata if isinstance(metadata, Mapping) else {}
            meta_hits = meta.get("search_results")
            hits = list(meta_hits) if isinstance(meta_hits, list) else self.search_hits.get(call_id)
            tool_name = _str(payload, "tool_name")
            start_lines = self.read_start_lines if tool_name == "read_file" else self.start_lines
            meta_start = meta.get("start_line")
            start_line = meta_start if isinstance(meta_start, int) else start_lines.get(call_id)
            meta_exit = meta.get("exit_code")
            out["exit_code"] = meta_exit if isinstance(meta_exit, int) else self.exit_codes.get(call_id)
            out["summary"] = summarize(
                tool_name,
                self._arguments.pop(call_id, {}),
                _str(payload, "result"),
                failed=payload.get("status") != "success",
                matches=len(hits) if hits is not None else None,
                start_line=start_line,
            )
            out["search_results"] = list(hits) if hits is not None else None
            self._call_parents.pop(call_id, None)
        elif event_type == "turn_started" and spawn is not None:
            out["parent_call_id"] = parent_call_id
            step: Payload = {
                "session_id": spawn[1],
                "agent_id": agent_id,
                "parent_id": _str(payload, "parent_id"),
                "parent_call_id": parent_call_id,
                "turn": payload.get("turn"),
                "started_at": payload.get("started_at", payload.get("ts")),
            }
            return [(event_type, out), (SUBAGENT_STEP, step)]
        else:
            return [(event_type, out)]
        out["parent_call_id"] = parent_call_id
        return [(event_type, out)]


__all__ = ["SUBAGENT_STEP", "EventFields"]
