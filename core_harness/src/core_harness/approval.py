"""Tool calls that wait for a person: finding them in history and answering them."""

from __future__ import annotations

import hashlib
import json
from typing import Any, Dict, List, Mapping, Union

from core_ai.types import Message

from core_harness.tools import Tool
from core_harness.types import ToolCall

Decision = Union[bool, str]
"""``True`` approves; ``False`` or a reason denies."""

UNAVAILABLE = "This call needs approval, which isn't available here."
ABANDONED = "This call was not approved; the conversation moved on."
APPROVAL_OF = "approval_of"
"""Call metadata naming the tool definition a person was asked to approve."""


def fingerprint(tool: Tool) -> str:
    return hashlib.sha256(json.dumps(tool.get_schema(), sort_keys=True, default=str).encode()).hexdigest()


def stale_calls(calls: List[ToolCall], tools: Mapping[str, Tool],
                decisions: Mapping[str, Decision]) -> List[str]:
    """Approved calls whose tool is gone, or is no longer the one that was shown."""
    return [call.name for call in calls if decisions.get(call.id) is True and (
        (tool := tools.get(call.name)) is None
        or APPROVAL_OF in call.metadata and call.metadata[APPROVAL_OF] != fingerprint(tool))]


def unanswered_calls(messages: List[Message]) -> List[ToolCall]:
    """The calls of a final assistant message that has no tool results yet."""
    if not messages or messages[-1].role != "assistant" or not messages[-1].tool_calls:
        return []
    metadata = messages[-1].tool_call_metadata or {}
    return [
        ToolCall(id=call["id"], name=call["function"]["name"],
                 arguments=_arguments(call["function"].get("arguments")),
                 metadata=dict(metadata.get(call["id"], {})))
        for call in messages[-1].tool_calls
    ]


def _arguments(raw: str | None) -> Dict[str, Any]:
    """The arguments of a stored call; history written elsewhere may not hold an object."""
    try:
        arguments = json.loads(raw or "{}")
    except json.JSONDecodeError:
        arguments = None
    return arguments if isinstance(arguments, dict) else {"_decode_error": f"Invalid tool arguments: {raw}"}


def close_unanswered(messages: List[Message]) -> List[Message]:
    closing = [Message(role="tool", content=ABANDONED, tool_call_id=call.id) for call in unanswered_calls(messages)]
    return [*messages, *closing] if closing else messages


def denial(decision: Decision | None) -> str | None:
    if decision is True:
        return None
    if decision is None:
        return UNAVAILABLE
    return f"The user denied this call. {decision}" if isinstance(decision, str) else "The user denied this call."


def require_decisions(calls: List[ToolCall], decisions: Mapping[str, Decision]) -> None:
    if missing := [call.id for call in calls if call.id not in decisions]:
        raise ValueError(f"missing approval decision for: {', '.join(missing)}")
