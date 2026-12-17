import hashlib
import json
from typing import Any, Dict, List, Literal, Optional, Union

from pydantic import BaseModel


Content = Union[str, List[Dict[str, Any]]]


# The unified message format going INTO the provider
class Message(BaseModel):
    role: Literal["user", "assistant", "system", "tool"]
    content: Content  # Text or canonical text/image parts
    tool_calls: Optional[List[Dict[str, Any]]] = None
    tool_call_id: Optional[str] = None
    # Provider-owned metadata keyed by canonical tool-call id. This stays out of
    # the shared tool-call schema while allowing lossless provider round trips.
    tool_call_metadata: Optional[Dict[str, Dict[str, Any]]] = None
    # Opaque provider continuation data, ignored by other providers.
    provider_state: Optional[Dict[str, Any]] = None

    def assistant_signature(self) -> str:
        """Reject stale continuation data when a projection edits this message."""
        body = json.dumps([self.content, self.tool_calls], sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(body.encode()).hexdigest()


# The strict event stream coming OUT of the provider
class StreamEvent(BaseModel):
    type: Literal[
        "text_start",
        "text_delta",
        "reasoning_delta",
        "provider_state",
        "toolcall_start",
        "toolcall_delta",
        "toolcall_arguments",
        "retry",
        "usage",
        "incomplete",
        "done",
    ]
    content_index: int = 0
    delta: Optional[str] = None
    tool_call_id: Optional[str] = None
    tool_name: Optional[str] = None
    tool_call_metadata: Optional[Dict[str, Any]] = None
    provider_state: Optional[Dict[str, Any]] = None
    # ``prompt_tokens`` is the whole prompt. ``cache_read_tokens`` and
    # ``cache_write_tokens`` are the parts of it the provider read from or
    # wrote to its prompt cache.
    prompt_tokens: Optional[int] = None
    cache_read_tokens: Optional[int] = None
    cache_write_tokens: Optional[int] = None
    completion_tokens: Optional[int] = None
    reasoning_tokens: Optional[int] = None
    total_tokens: Optional[int] = None
    retry_after: Optional[float] = None
    retry_attempt: Optional[int] = None
    retry_reason: Optional[str] = None
    retry_resets_stream: bool = False
    # Set on ``incomplete``: why the provider stopped before finishing, as it
    # reported it (OpenAI Responses: ``max_output_tokens``, ``content_filter``).
    incomplete_reason: Optional[str] = None
