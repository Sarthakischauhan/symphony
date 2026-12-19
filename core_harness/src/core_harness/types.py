from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional, Union

from core_ai.models.registry import context_limits
from core_ai.types import Content, Message
from pydantic import BaseModel, ConfigDict, Field, model_validator

from core_harness.budget import DEFAULT_COMPACT_RATIO, ContextBudget
from core_harness.offload import DEFAULT_OFFLOAD_RATIO, DEFAULT_OFFLOAD_TARGET_RATIO, OffloadPolicy

logger = logging.getLogger(__name__)

__all__ = [
    "Answer", "DEFAULT_SUBAGENT_SYSTEM_PROMPT", "EVENT_SCHEMA_VERSION", "HarnessCancelled", "HarnessConfig",
    "HarnessLimitExceeded", "HarnessResult", "Interrupt", "Op", "PendingToolCall", "RunLimits", "SettingsSource",
    "ToolCall", "ToolResult", "ToolResultStatus", "UsageTotals", "UserInput", "load_harness_config",
    "resolve_harness_config",
]

DEFAULT_SUBAGENT_SYSTEM_PROMPT = (
    "You are a subagent spawned to complete one focused task. Use tools as "
    "needed. Do not ask the user. Return a concise, complete answer for the "
    "parent agent."
)
EVENT_SCHEMA_VERSION = 1
_REMOVED_KEYS = {
    "tool_output_dir", "tool_result_keep_recent", "tool_result_prune_tokens",
    "context_compact_threshold", "compaction_keep_recent",
}

ToolResultStatus = Literal["success", "error", "timeout", "cancelled"]


class HarnessConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    max_turns: Optional[int] = Field(default=8, ge=1)
    max_tool_calls: Optional[int] = Field(default=None, ge=1)
    max_runtime_seconds: Optional[float] = Field(default=None, gt=0)
    max_tokens: Optional[int] = Field(default=None, ge=1)
    tool_result_max_chars: Optional[int] = Field(default=32_000, ge=1)
    context_warn_threshold: Optional[int] = Field(default=None, ge=0)
    context_compact_ratio: Optional[float] = Field(default=DEFAULT_COMPACT_RATIO, gt=0, le=1)
    context_compact_ceiling_tokens: Optional[int] = Field(default=None, ge=1)
    context_reserve_tokens: int = Field(default=0, ge=0)
    context_growth_turns: int = Field(default=0, ge=0)
    context_offload_ratio: Optional[float] = Field(default=DEFAULT_OFFLOAD_RATIO, gt=0, le=1)
    context_offload_target_ratio: float = Field(default=DEFAULT_OFFLOAD_TARGET_RATIO, gt=0, le=1)
    context_offload_keep_recent: int = Field(default=8, ge=0)
    context_offload_min_chars: int = Field(default=2_000, ge=1)
    context_offload_ceiling_tokens: Optional[int] = Field(default=None, ge=1)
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

    @model_validator(mode="after")
    def _check_offload(self) -> "HarnessConfig":
        self.offload_policy()
        return self

    def offload_policy(self) -> OffloadPolicy:
        return OffloadPolicy(ratio=self.context_offload_ratio, target_ratio=self.context_offload_target_ratio,
                             keep_recent=self.context_offload_keep_recent,
                             min_chars=self.context_offload_min_chars,
                             ceiling_tokens=self.context_offload_ceiling_tokens)

    def context_budget(self) -> ContextBudget:
        return ContextBudget(ratio=self.context_compact_ratio, ceiling_tokens=self.context_compact_ceiling_tokens,
                             reserve_tokens=self.context_reserve_tokens, growth_turns=self.context_growth_turns)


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


class ToolResult(BaseModel):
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


@dataclass(frozen=True)
class Interrupt:
    reason: str = "cancelled"


@dataclass(frozen=True)
class Answer:
    request_id: str
    value: str = ""


@dataclass(frozen=True)
class UserInput:
    content: Content


Op = Union[Interrupt, Answer, UserInput]


class HarnessCancelled(RuntimeError):
    pass


class HarnessLimitExceeded(RuntimeError):
    def __init__(self, limit: str, value: float, maximum: float, message: str = "") -> None:
        super().__init__(message or f"Harness exceeded {limit}={maximum:g}")
        self.limit, self.value, self.maximum = limit, value, maximum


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
