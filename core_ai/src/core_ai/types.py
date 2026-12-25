from __future__ import annotations

import hashlib
import json
from typing import Any, Dict, List, Literal, Optional, Union

from pydantic import BaseModel

Content = Union[str, List[Dict[str, Any]]]


class Message(BaseModel):
    role: Literal["user", "assistant", "system", "tool"]
    content: Content
    tool_calls: Optional[List[Dict[str, Any]]] = None
    tool_call_id: Optional[str] = None
    tool_call_metadata: Optional[Dict[str, Dict[str, Any]]] = None
    provider_state: Optional[Dict[str, Any]] = None
    id: Optional[str] = None

    def assistant_signature(self) -> str:
        body = json.dumps([self.content, self.tool_calls], sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(body.encode()).hexdigest()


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
    incomplete_reason: Optional[str] = None
