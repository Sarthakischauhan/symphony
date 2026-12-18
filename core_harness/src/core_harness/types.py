"""Value types: config, tool calls, results, events, inbound ops, errors, and ``Tool``."""

from __future__ import annotations

import inspect
import json
import logging
from contextvars import ContextVar
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any, Callable, Dict, List, Literal, Optional, Union

from pydantic import BaseModel, ConfigDict, Field, model_validator

from core_ai.models.registry import context_limits
from core_ai.types import Content, Message

logger = logging.getLogger(__name__)

# --- config -----------------------------------------------------------------

DEFAULT_SUBAGENT_SYSTEM_PROMPT = (
    "You are a subagent spawned to complete one focused task. Use tools as "
    "needed. Do not ask the user. Return a concise, complete answer for the "
    "parent agent."
)
_REMOVED_KEYS = {
    "tool_output_dir", "tool_result_keep_recent", "tool_result_prune_tokens",
    "context_compact_threshold", "compaction_keep_recent",
}


class HarnessConfig(BaseModel):
    """Runtime limits and context policy for one harness."""

    model_config = ConfigDict(extra="forbid")

    max_turns: Optional[int] = Field(default=8, ge=1)
    max_tool_calls: Optional[int] = Field(default=None, ge=1)
    max_runtime_seconds: Optional[float] = Field(default=None, gt=0)
    max_tokens: Optional[int] = Field(default=None, ge=1)
    tool_result_max_chars: Optional[int] = Field(default=32_000, ge=1)
    context_warn_threshold: Optional[int] = Field(default=None, ge=0)
    context_compact_ratio: Optional[float] = Field(default=0.8, gt=0, le=1)
    context_target_tokens: Optional[int] = Field(default=None, ge=1)
    compaction_keep_recent_tools: int = Field(default=32, ge=1)
    max_spawn_depth: int = Field(default=1, ge=0)
    spawn_max_turns: Optional[int] = Field(default=None, ge=1)
    max_parallel_tool_calls: int = Field(default=3, ge=1)
    inbox_batch_items: int = Field(default=16, ge=1)
    inbox_batch_chars: int = Field(default=64_000, ge=1)
    inbox_wake_budget: Optional[int] = Field(default=5, ge=0)
    subagent_system_prompt: str = Field(default=DEFAULT_SUBAGENT_SYSTEM_PROMPT, min_length=1)
    context_limits: dict[str, int] = Field(default_factory=context_limits)

    @model_validator(mode="before")
    @classmethod
    def _drop_removed_keys(cls, data: Any) -> Any:
        if isinstance(data, dict) and (stale := sorted(_REMOVED_KEYS & data.keys())):
            logger.warning(
                "Ignoring removed harness config keys: %s. Delete them from your config; "
                "they will be rejected in a future release.", ", ".join(stale),
            )
            data = {key: value for key, value in data.items() if key not in _REMOVED_KEYS}
        return data


SettingsSource = Union[HarnessConfig, str, Path]


def load_harness_config(path: str | Path) -> HarnessConfig:
    """Read a JSON file; values may sit at the top level or under ``harness``."""
    source = Path(path).expanduser().resolve()
    if not source.exists():
        raise ValueError(f"Config file does not exist: {source}")
    try:
        payload = json.loads(source.read_text(encoding="utf-8"))
    except OSError as exc:
        raise ValueError(f"Unable to read config file {source}: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise ValueError(f"Invalid JSON in config file {source}: {exc}") from exc
    if not isinstance(payload, dict):
        raise ValueError(f"Config file {source} must contain a JSON object")
    section = payload.get("harness", payload)
    if not isinstance(section, dict):
        raise ValueError(f"The harness section in {source} must be a JSON object")
    return HarnessConfig.model_validate({**HarnessConfig().model_dump(), **section})


def resolve_harness_config(source: SettingsSource) -> HarnessConfig:
    return source if isinstance(source, HarnessConfig) else load_harness_config(source)


# --- tool calls and results ----------------------------------------------------

ToolResultStatus = Literal["success", "error", "timeout", "cancelled"]


class PendingToolCall(BaseModel):
    id: str
    name: Optional[str] = None
    arguments_json: str = ""
    metadata: Dict[str, Any] = Field(default_factory=dict)


class ToolCall(BaseModel):
    id: str
    name: str
    arguments: Dict[str, Any] = Field(default_factory=dict)
    metadata: Dict[str, Any] = Field(default_factory=dict)
    result_status: Optional[ToolResultStatus] = None


class ToolResult(BaseModel):
    """Outcome of one tool call. ``for_model`` prefixes failures for the model."""

    status: ToolResultStatus
    content: Content
    error_type: Optional[str] = None

    def for_model(self) -> Content:
        if self.status == "success":
            return self.content
        text = self.content if isinstance(self.content, str) else str(self.content)
        error = f"{self.error_type}: " if self.error_type else ""
        return f"[tool:{self.status}] {error}{text}"


class UsageTotals(BaseModel):
    prompt_tokens: int = 0
    completion_tokens: int = 0
    reasoning_tokens: int = 0
    total_tokens: int = 0

    def add(self, other: "UsageTotals", sign: int = 1) -> None:
        for name in type(self).model_fields:
            setattr(self, name, getattr(self, name) + sign * getattr(other, name))


class RunLimits(BaseModel):
    max_turns: Optional[int] = Field(default_factory=lambda: HarnessConfig().max_turns)
    max_tool_calls: Optional[int] = None
    max_runtime_seconds: Optional[float] = None
    max_tokens: Optional[int] = None


class HarnessResult(BaseModel):
    output_text: str
    messages: List[Message]
    tool_calls: List[ToolCall] = Field(default_factory=list)
    usage: UsageTotals = Field(default_factory=UsageTotals)
    context_limit: Optional[int] = None
    context_left: Optional[int] = None


# --- control-plane events ---------------------------------------------------------

EVENT_SCHEMA_VERSION = 1


class ControlPlaneEventType(str, Enum):
    """Every event name the harness emits (string-compatible)."""

    RUN_STARTED = "run_started"
    RUN_COMPLETED = "run_completed"
    RUN_FAILED = "run_failed"
    RUN_CANCELLED = "run_cancelled"
    RUN_LIMIT_EXCEEDED = "run_limit_exceeded"
    TURN_STARTED = "turn_started"
    TURN_COMPLETED = "turn_completed"
    RESPONSE_INTERRUPTED = "response_interrupted"
    TEXT_DELTA = "text_delta"
    REASONING_DELTA = "reasoning_delta"
    MODEL_RETRY_SCHEDULED = "model_retry_scheduled"
    TOOL_CALL_STARTED = "tool_call_started"
    TOOL_CALL_DELTA = "tool_call_delta"
    TOOL_CALL_ARGUMENTS = "tool_call_arguments"
    TOOL_EXECUTION_STARTED = "tool_execution_started"
    TOOL_EXECUTION_COMPLETED = "tool_execution_completed"
    USAGE = "usage"
    CONTEXT = "context"
    CONTEXT_WARNING = "context_warning"
    CONTEXT_IMAGE_PROJECTION = "context_image_projection"
    COMPACTION_STARTED = "compaction_started"
    COMPACTION_COMPLETED = "compaction_completed"
    MESSAGE_INJECTED = "message_injected"
    RUN_SUMMARY = "run_summary"
    RUN_PHASE = "run_phase"
    ASSISTANT_MESSAGE_STARTED = "assistant_message_started"
    ASSISTANT_MESSAGE_COMPLETED = "assistant_message_completed"
    REASONING_COMPLETED = "reasoning_completed"
    TOOL_EXECUTION_FAILED = "tool_execution_failed"
    TOOL_DENIED = "tool_denied"
    APPROVAL_REQUIRED = "approval_required"
    APPROVAL_RESOLVED = "approval_resolved"
    USER_INPUT_REQUESTED = "user_input_requested"
    USER_INPUT_RECEIVED = "user_input_received"
    QUESTION_ASKED = "question_asked"
    RUN_PROGRESS = "run_progress"
    RUN_METRICS = "run_metrics"
    CONFIG_CHANGED = "config_changed"
    CHILD_PROGRESS = "child_progress"
    AGENT_SPAWNED = "agent_spawned"
    AGENT_COMPLETED = "agent_completed"
    AGENT_FAILED = "agent_failed"
    WAITING_FOR_CHILDREN = "waiting_for_children"
    ARTIFACT_CREATED = "artifact_created"
    ARTIFACT_UPDATED = "artifact_updated"
    ARTIFACT_DELETED = "artifact_deleted"
    INBOX_ITEM_RECEIVED = "inbox_item_received"
    INBOX_WAKE_SUPPRESSED = "inbox_wake_suppressed"
    INBOX_FAILED = "inbox_failed"
    MCP_STATUS = "mcp_status"


class ControlPlaneEvent(BaseModel):
    event_type: str
    payload: Dict[str, Any] = Field(default_factory=dict)

    @classmethod
    def typed(cls, event_type: Union[ControlPlaneEventType, str],
              payload: Optional[Dict[str, Any]] = None) -> "ControlPlaneEvent":
        return cls(event_type=event_name(event_type), payload=payload or {})


def event_name(event_type: Union[str, ControlPlaneEventType]) -> str:
    return event_type.value if isinstance(event_type, ControlPlaneEventType) else event_type


# --- operations a client sends into a run -------------------------------------------


@dataclass(frozen=True)
class Interrupt:
    """Stop the active run. ``reason`` is reported on ``run_cancelled``."""

    reason: str = "cancelled"


@dataclass(frozen=True)
class Answer:
    """Reply to the question asked with this ``request_id``."""

    request_id: str
    value: str = ""


@dataclass(frozen=True)
class UserInput:
    """A user message for the active run, read at its next turn."""

    content: Content


Op = Union[Interrupt, Answer, UserInput]

# --- errors ---------------------------------------------------------------------


class HarnessCancelled(RuntimeError):
    """The task running ``CoreHarness.run`` was cancelled."""


class HarnessLimitExceeded(RuntimeError):
    """A configured run limit was exceeded."""

    def __init__(self, limit: str, value: float, maximum: float, message: str = "") -> None:
        super().__init__(message or f"Harness exceeded {limit}={maximum:g}")
        self.limit, self.value, self.maximum = limit, value, maximum


# --- tools ------------------------------------------------------------------------

current_tool_call_id: ContextVar[str] = ContextVar("tool_call_id", default="")
_JSON_TYPES = {str: "string", int: "integer", float: "number", bool: "boolean", dict: "object", list: "array"}


class Tool:
    """A model-callable function. Subclasses may skip ``func`` and override ``execute``.

    Without explicit ``parameters`` the schema is inferred from ``func``'s
    signature. A parameter named ``sink`` receives the event sink instead of
    a model argument.
    """

    def __init__(self, func: Optional[Callable[..., Any]] = None, *, name: Optional[str] = None,
                 description: Optional[str] = None, parameters: Optional[Dict[str, Any]] = None,
                 parallel: bool = False) -> None:
        self.func = func
        self.name = name or (func.__name__ if func else "")
        self.description = description or (inspect.getdoc(func) if func else None) or "No description provided."
        self.signature = inspect.signature(func) if func else None
        self.parameters = parameters
        self.parallel = parallel

    def get_schema(self) -> Dict[str, Any]:
        return {"name": self.name, "description": self.description,
                "parameters": self.parameters if self.parameters is not None else self._infer_parameters()}

    def _infer_parameters(self) -> Dict[str, Any]:
        properties: Dict[str, Any] = {}
        required: List[str] = []
        for name, param in (self.signature.parameters.items() if self.signature else ()):
            if name == "sink" or param.kind in (param.VAR_POSITIONAL, param.VAR_KEYWORD):
                continue
            annotation = str if param.annotation is param.empty else param.annotation
            properties[name] = {"type": _JSON_TYPES.get(annotation, "string"), "description": f"Parameter {name}"}
            if param.default is param.empty:
                required.append(name)
        return {"type": "object", "properties": properties, "required": required}

    async def execute(self, *, sink: Any, args: Dict[str, Any]) -> Any:
        if self.func is None or self.signature is None:
            raise NotImplementedError(f"{type(self).__name__}.execute")
        params = self.signature.parameters
        takes_any = any(param.kind == param.VAR_KEYWORD for param in params.values())
        kwargs = {key: value for key, value in args.items()
                  if takes_any or (key in params and params[key].kind != params[key].VAR_KEYWORD)}
        if "sink" in params:
            kwargs["sink"] = sink
        result = self.func(**kwargs)
        return await result if inspect.isawaitable(result) else result
