from __future__ import annotations

import hashlib
import json
from typing import Any, Dict, List, Literal, Optional, Union

from pydantic import BaseModel, ConfigDict, Field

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


class ModelSettings(BaseModel):
    """Request options for a model. Unset fields keep the provider's default."""

    model_config = ConfigDict(extra="forbid")

    temperature: Optional[float] = None
    top_p: Optional[float] = None
    max_output_tokens: Optional[int] = Field(default=None, ge=1)
    tool_choice: Optional[str] = None
    """``auto``, ``required``, ``none``, or the name of one tool."""
    cache_ttl: Optional[Literal["5m", "1h"]] = None
    """Prompt cache lifetime. Only Anthropic offers a choice."""
    extra_body: Dict[str, Any] = Field(default_factory=dict)
    """Provider-specific request fields, merged over the generated payload."""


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
    cache_write_1h_tokens: Optional[int] = None
    """The part of ``cache_write_tokens`` that Anthropic keeps for an hour, at a higher price."""
    completion_tokens: Optional[int] = None
    reasoning_tokens: Optional[int] = None
    total_tokens: Optional[int] = None
    retry_after: Optional[float] = None
    retry_attempt: Optional[int] = None
    retry_reason: Optional[str] = None
    retry_resets_stream: bool = False
    incomplete_reason: Optional[str] = None
