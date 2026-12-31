"""Tool calls that wait for a person: finding them in history and answering them."""

from __future__ import annotations

import hashlib
import json
from typing import Any, Callable, Dict, List, Mapping, Union

from core_ai.types import Message

from core_harness.context import open_call_ids, order_tool_results
from core_harness.tools import Tool
from core_harness.types import ToolCall

Decision = Union[bool, str]
"""``True`` approves; ``False`` or a reason denies."""

UNAVAILABLE = "This call needs approval, which isn't available here."
ABANDONED = "This call was not approved; the conversation moved on."
INTERRUPTED = ("[tool:cancelled] Interrupted before it finished. It may have partially run; "
               "check its effects before repeating it.")
NOT_RUN = "[tool:cancelled] Not run: the run stopped first."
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


def open_calls(messages: List[Message]) -> List[ToolCall]:
    """The calls behind ``open_call_ids``."""
    missing = set(open_call_ids(messages))
    if not missing:
        return []
    asking = next(message for message in reversed(messages) if message.role == "assistant")
    return [call for call in unanswered_calls([asking]) if call.id in missing]


def close_open_calls(messages: List[Message], text: Callable[[str], str]) -> List[Message]:
    """Answer the last calls that have no result with ``text(call_id)``, in call order."""
    missing = open_call_ids(messages)
    if not missing:
        return messages
    closed = [*messages, *(Message(role="tool", content=text(call_id), tool_call_id=call_id) for call_id in missing)]
    order_tool_results(closed)
    return closed


def denial(decision: Decision | None) -> str | None:
    if decision is True:
        return None
    if decision is None:
        return UNAVAILABLE
    return f"The user denied this call. {decision}" if isinstance(decision, str) else "The user denied this call."


def require_decisions(calls: List[ToolCall], decisions: Mapping[str, Decision]) -> None:
    if missing := [call.id for call in calls if call.id not in decisions]:
        raise ValueError(f"missing approval decision for: {', '.join(missing)}")
