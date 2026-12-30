from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, List, Literal, Mapping, Optional

from core_ai.types import Message
from pydantic import BaseModel, ConfigDict, Field

ThinkingLevel = Literal["none", "minimal", "low", "medium", "high", "xhigh", "max"]
RunStatus = Literal["queued", "running", "waiting", "completed", "failed", "cancelled"]


@dataclass(frozen=True)
class RunContext:
    session_id: str
    principal_id: Optional[str] = None
    metadata: Mapping[str, Any] = field(default_factory=dict)


class RunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    message: str = Field(..., min_length=1)
    conversation: Optional[List[Message]] = None
    session_id: Optional[str] = Field(default=None, min_length=1)
    model_id: Optional[str] = Field(default=None, min_length=1)
    reasoning_effort: Optional[ThinkingLevel] = None
    start_at: Optional[float] = Field(default=None, gt=0, description=(
        "Start the run at this Unix time. Only a server that stores its runs accepts it."))


@dataclass(frozen=True)
class RunSubmission:
    context: RunContext
    request: RunRequest


class RegistryModel(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    id: str
    label: str
    thinking_levels: List[ThinkingLevel] = Field(alias="thinkingLevels")
    context_window: Optional[int] = Field(default=None, alias="contextWindow")


class RegistryProvider(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    id: str
    label: str
    logo: str
    default_model: str = Field(alias="defaultModel")
    models: List[RegistryModel]


class ModelRegistryResponse(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    default_provider_id: str = Field(alias="defaultProviderId")
    providers: List[RegistryProvider]


class RunAccepted(BaseModel):
    run_id: str
    session_id: str
    status: RunStatus
    events_url: str


class AnswerRequest(BaseModel):
    model_config = ConfigDict(
        extra="forbid",
        json_schema_extra={"description": "Reply to the ``question_asked`` event with this ``request_id``."},
    )

    request_id: str = Field(min_length=1)
    value: str = ""


class RunInterrupted(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={"description": "``interrupted`` is false when the run had no active turn to stop."},
    )

    interrupted: bool


class RunStatusResponse(BaseModel):
    run_id: str
    session_id: str
    status: RunStatus
    created_at: float
    started_at: Optional[float] = None
    finished_at: Optional[float] = None
    error: Optional[str] = None
    attempts: int = Field(default=0, description="Restarts and retries so far")
    next_run_at: Optional[float] = Field(default=None, description="When a stored run is due to start or continue")


class SignalReceived(BaseModel):
    model_config = ConfigDict(json_schema_extra={
        "description": "``accepted`` is false when the signal was already delivered, expired, or is no longer awaited."})

    accepted: bool
