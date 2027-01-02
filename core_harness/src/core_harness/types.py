from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional, Union

from core_ai.models.registry import context_limits
from core_ai.types import Content, Message
from pydantic import BaseModel, ConfigDict, Field, model_validator

logger = logging.getLogger(__name__)

__all__ = [
    "Answer", "DEFAULT_SUBAGENT_SYSTEM_PROMPT", "EVENT_SCHEMA_VERSION", "GuardrailTripped", "HarnessCancelled", "HarnessConfig",
    "HarnessLimitExceeded", "HarnessResult", "Interrupt", "Op", "PendingToolCall", "RunLimits", "SettingsSource",
    "ToolCall", "ToolResult", "ToolResultStatus", "UsageTotals", "load_harness_config",
    "resolve_harness_config",
]

DEFAULT_SUBAGENT_SYSTEM_PROMPT = (
    "You are a subagent spawned to complete one focused task. Use tools as "
    "needed. Do not ask the user. Return a concise, complete answer for the "
    "parent agent."
)
EVENT_SCHEMA_VERSION = 1
CUT_OFF_REASONS = frozenset({
    "max_output_tokens", "context_window_exceeded", "stream_ended", "connection", "stalled", "sleep",
})
_REMOVED_KEYS = {
    "tool_output_dir", "tool_result_keep_recent", "tool_result_prune_tokens",
    "context_compact_threshold", "compaction_keep_recent", "inbox_wake_budget",
}

ToolResultStatus = Literal["success", "error", "timeout", "cancelled"]


class HarnessConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    max_turns: Optional[int] = Field(default=8, ge=1)
    max_tool_calls: Optional[int] = Field(default=None, ge=1)
    max_runtime_seconds: Optional[float] = Field(default=None, gt=0)
    max_tokens: Optional[int] = Field(default=None, ge=1)
    max_cost_usd: Optional[float] = Field(default=None, gt=0)
    fallback_model_id: Optional[str] = None
    wait_for_background: bool = False
    max_reply_continuations: Optional[int] = Field(default=None, ge=0)
    max_outage_seconds: Optional[float] = Field(default=None, ge=0)
    tool_result_max_chars: Optional[int] = Field(default=32_000, ge=1)
    context_warn_threshold: Optional[int] = Field(default=None, ge=0)
    context_compact_ratio: Optional[float] = Field(default=0.8, gt=0, le=1)
    context_target_tokens: Optional[int] = Field(default=None, ge=1)
    compaction_keep_recent_tools: int = Field(default=32, ge=1)
    max_spawn_depth: int = Field(default=1, ge=0)
    spawn_max_turns: Optional[int] = Field(default=None, ge=1)
    max_parallel_tool_calls: int = Field(default=3, ge=1)
    max_background_children: int = Field(default=6, ge=1)
    max_restarts: int = Field(default=3, ge=0)
    inbox_batch_items: int = Field(default=16, ge=1)
    inbox_batch_chars: int = Field(default=64_000, ge=1)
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
    problem: Optional[str] = Field(default=None, exclude=True)


class ToolResult(BaseModel):
    status: ToolResultStatus
    content: Content
    error_type: Optional[str] = None
    metadata: Dict[str, Any] = Field(default_factory=dict)

    def for_model(self) -> Content:
        if self.status == "success":
            return self.content
        text = self.content if isinstance(self.content, str) else str(self.content)
        error = f"{self.error_type}: " if self.error_type else ""
        return f"[tool:{self.status}] {error}{text}"


class UsageTotals(BaseModel):
    """Tokens and catalog-price cost. ``prompt_tokens`` includes the cache reads and writes."""

    prompt_tokens: int = 0
    completion_tokens: int = 0
    reasoning_tokens: int = 0
    total_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    cost_usd: float = 0.0

    def add(self, other: "UsageTotals", sign: int = 1) -> None:
        self.prompt_tokens += sign * other.prompt_tokens
        self.completion_tokens += sign * other.completion_tokens
        self.reasoning_tokens += sign * other.reasoning_tokens
        self.total_tokens += sign * other.total_tokens
        self.cache_read_tokens += sign * other.cache_read_tokens
        self.cache_write_tokens += sign * other.cache_write_tokens
        self.cost_usd += sign * other.cost_usd


class RunLimits(BaseModel):
    max_turns: Optional[int] = Field(default_factory=lambda: HarnessConfig().max_turns)
    max_tool_calls: Optional[int] = None
    max_runtime_seconds: Optional[float] = None
    max_tokens: Optional[int] = None
    max_cost_usd: Optional[float] = None


class HarnessResult(BaseModel):
    output_text: str
    messages: List[Message]
    tool_calls: List[ToolCall] = Field(default_factory=list)
    usage: UsageTotals = Field(default_factory=UsageTotals)
    context_limit: Optional[int] = None
    context_left: Optional[int] = None
    stop_reason: str = "completed"
    output: Any = None
    """The validated ``output_type`` value, when the harness was given one."""
    approvals: List[ToolCall] = Field(default_factory=list)
    """Calls waiting for ``CoreHarness.resume`` when ``stop_reason`` is ``approval_required``."""


@dataclass(frozen=True)
class Interrupt:
    reason: str = "cancelled"


@dataclass(frozen=True)
class Answer:
    request_id: str
    value: str = ""


Op = Union[Interrupt, Answer]


class HarnessCancelled(RuntimeError):
    pass


class GuardrailTripped(RuntimeError):
    def __init__(self, stage: Literal["input", "output"], reason: str) -> None:
        super().__init__(reason)
        self.stage, self.reason = stage, reason


class HarnessLimitExceeded(RuntimeError):
    def __init__(self, limit: str, value: float, maximum: float, message: str = "") -> None:
        super().__init__(message or f"Harness exceeded {limit}={maximum:g}")
        self.limit, self.value, self.maximum = limit, value, maximum
        self.result: Optional[HarnessResult] = None
        """What the run produced before it stopped."""


def load_harness_config(path: str | Path) -> HarnessConfig:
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
