"""Request and response models, ``ServerConfig``, and the model catalog served at ``GET /models``."""

from __future__ import annotations

import os
import uuid
from dataclasses import dataclass, field, fields
from typing import Any, Awaitable, Callable, Dict, List, Literal, Mapping, Optional

from fastapi import Request
from pydantic import BaseModel, ConfigDict, Field

from core_ai.models import ModelInfo
from core_ai.providers.catalog import get_provider
from core_ai.registry import ModelRegistry
from core_ai.types import Message
from core_harness import (Addon, HarnessConfig, Persistence, PersistenceAddon, SubagentAddon, Tool,
                          compaction_from_config)

ThinkingLevel = Literal["none", "minimal", "low", "medium", "high", "xhigh", "max"]
RunStatus = Literal["queued", "running", "completed", "failed", "cancelled"]
DEFAULT_SYSTEM_PROMPT = "You are a helpful agent."
_MODEL_ENV = ("SYMPHONY_MODEL", "OPENAI_MODEL", "ANTHROPIC_MODEL", "GEMINI_MODEL", "GROK_MODEL", "XAI_MODEL",
              "OPENROUTER_MODEL", "VERCEL_MODEL", "AI_GATEWAY_MODEL", "OLLAMA_MODEL", "LOCAL_MODEL")

# --- wire models ------------------------------------------------------------------


@dataclass(frozen=True)
class RunContext:
    """Application-resolved identity and storage session for a run.

    Applications should use ``principal_id`` and/or an opaque, namespaced
    ``session_id`` to keep tenant conversations isolated.
    """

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


@dataclass(frozen=True)
class RunSubmission:
    """Accepted request plus resolved identity, suitable for queue serialization."""

    context: RunContext
    request: RunRequest


@dataclass(frozen=True)
class SupportedModel:
    """An allowlist entry: only these ``provider:model`` slugs are advertised and accepted."""

    slug: str
    label: str = ""

    def __post_init__(self) -> None:
        slug = self.slug.strip()
        if not slug:
            raise ValueError("model slug must not be empty")
        object.__setattr__(self, "slug", slug)
        object.__setattr__(self, "label", self.label.strip() or slug)


class RegistryModel(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    id: str
    label: str
    thinking_levels: List[ThinkingLevel] = Field(alias="thinkingLevels")
    # The model's context window in tokens; omitted when the catalog has none.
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
    """Reply to the ``question_asked`` event with this ``request_id``."""

    model_config = ConfigDict(extra="forbid")

    request_id: str = Field(min_length=1)
    value: str = ""


class RunInterrupted(BaseModel):
    """``interrupted`` is false when the run had no active turn to stop."""

    interrupted: bool


class RunStatusResponse(BaseModel):
    run_id: str
    session_id: str
    status: RunStatus
    created_at: float
    started_at: Optional[float] = None
    finished_at: Optional[float] = None
    error: Optional[str] = None


# --- server configuration -----------------------------------------------------------

AddonFactory = Callable[[RunContext], Addon]
SubagentFactory = Callable[[RunContext], SubagentAddon]
RunContextResolver = Callable[[Request, Optional[str]], Awaitable[RunContext]]
RunAuthorizer = Callable[[Request, RunContext], Awaitable[bool]]


async def anonymous_run_context(request: Request, requested_session_id: Optional[str]) -> RunContext:
    """Single-tenant default; authenticated apps should replace this resolver."""
    return RunContext(session_id=requested_session_id or str(uuid.uuid4()))


async def allow_run_access(request: Request, context: RunContext) -> bool:
    """Single-tenant default authorizer."""
    return True


@dataclass
class ServerConfig:
    """Everything needed to build a ``CoreHarness`` per run, plus HTTP request policy.

    ``supported_models`` is an optional allowlist on top of the live registry.
    The harness-named fields (``max_turns`` … ``max_parallel_tool_calls``) are
    passed through to ``HarnessConfig``.
    """

    registry: ModelRegistry
    model_id: str
    supported_models: List[SupportedModel] = field(default_factory=list)
    system_prompt: str = DEFAULT_SYSTEM_PROMPT
    tools: List[Tool] = field(default_factory=list)
    persistence: Optional[Persistence] = None
    addon_factories: List[AddonFactory] = field(default_factory=list)
    enable_subagents: bool = False
    subagent_factory: Optional[SubagentFactory] = None
    resolve_run_context: RunContextResolver = anonymous_run_context
    authorize_run: RunAuthorizer = allow_run_access
    reasoning_effort: Optional[ThinkingLevel] = None
    max_turns: int = 8
    max_tool_calls: Optional[int] = None
    max_runtime_seconds: Optional[float] = None
    max_tokens: Optional[int] = None
    context_limits: Optional[Dict[str, int]] = None
    context_warn_threshold: Optional[int] = None
    context_compact_ratio: Optional[float] = 0.8
    tool_result_max_chars: Optional[int] = 32_000
    context_target_tokens: Optional[int] = None
    compaction_keep_recent_tools: int = 32
    max_spawn_depth: int = 1
    spawn_max_turns: Optional[int] = None
    max_parallel_tool_calls: int = 3
    cors_origins: List[str] = field(default_factory=list)
    max_request_bytes: int = 1_048_576
    max_message_chars: int = 32_000
    max_history_messages: int = 100
    max_history_chars: int = 500_000

    def __post_init__(self) -> None:
        for name in ("supported_models", "tools", "addon_factories", "cors_origins"):
            setattr(self, name, list(getattr(self, name) or []))
        slugs = [model.slug for model in self.supported_models]
        if len(slugs) != len(set(slugs)):
            raise ValueError("supported model slugs must be unique")
        if slugs and self.model_id not in slugs:
            raise ValueError("model_id must be present in supported_models")
        for name in ("max_turns", "compaction_keep_recent_tools", "max_parallel_tool_calls", "max_request_bytes",
                     "max_message_chars", "max_history_messages", "max_history_chars"):
            if getattr(self, name) <= 0:
                raise ValueError(f"{name} must be positive")
        if self.spawn_max_turns is not None and self.spawn_max_turns <= 0:
            raise ValueError("spawn_max_turns must be positive")
        if self.max_spawn_depth < 0:
            raise ValueError("max_spawn_depth must be non-negative")

    def to_harness_config(self) -> HarnessConfig:
        values = {f.name: getattr(self, f.name) for f in fields(self) if f.name in HarnessConfig.model_fields}
        if values["context_limits"] is None:
            del values["context_limits"]
        return HarnessConfig(**values)

    def addons_for_run(self, context: RunContext) -> list[Addon]:
        """Persistence, compaction, subagents, then each ``addon_factories`` add-on."""
        addons: list[Addon] = []
        if self.persistence is not None:
            addons.append(PersistenceAddon(self.persistence))
        if self.context_compact_ratio is not None:
            addons.append(compaction_from_config(self.to_harness_config()))
        if self.enable_subagents or self.subagent_factory is not None:
            addons.append((self.subagent_factory or (lambda _: SubagentAddon()))(context))
        return addons + [factory(context) for factory in self.addon_factories]


def build_config(*, registry: Optional[ModelRegistry] = None, model_id: Optional[str] = None,
                 **settings: Any) -> ServerConfig:
    """A ``ServerConfig`` with the default provider registry and a model from the environment when not given."""
    if registry is None:
        from core_ai.providers.defaults import build_default_registry

        registry = build_default_registry()
    return ServerConfig(registry=registry, model_id=_resolve_model_id(registry, model_id), **settings)


def _resolve_model_id(registry: ModelRegistry, model_id: Optional[str]) -> str:
    selected = model_id or next((os.environ[name] for name in _MODEL_ENV if os.getenv(name)), None)
    if selected:
        if ":" in selected:
            return selected
        provider = next((p for prefix, p in (("claude-", "anthropic"), ("gemini-", "gemini"), ("grok-", "grok"))
                         if selected.startswith(prefix)), "openai")
        return f"{provider}:{selected}"
    from core_ai.providers.defaults import default_model_id

    try:
        return default_model_id(registry)
    except RuntimeError:
        return "openai:gpt-5.6-luna"


# --- model catalog --------------------------------------------------------------------

_MODEL_LABELS = {"gpt-4.1": "GPT-4.1", "claude-3-7-sonnet-20250219": "Claude 3.7 Sonnet"}


def is_accepted_model(config: ServerConfig, model_id: str) -> bool:
    """A ``provider:model`` id routed by a registered provider and, if set, on the allowlist."""
    provider, separator, _ = model_id.partition(":")
    if not separator or provider not in config.registry.namespaces():
        return False
    return not config.supported_models or any(model.slug == model_id for model in config.supported_models)


def model_registry_response(config: ServerConfig) -> ModelRegistryResponse:
    providers = [provider for provider_id in config.registry.namespaces()
                 if (provider := _provider_response(config, provider_id)) is not None]
    selected = config.model_id.partition(":")[0]
    default = next((p.id for p in providers if p.id == selected), providers[0].id if providers else "")
    return ModelRegistryResponse(default_provider_id=default, providers=providers)


def _provider_response(config: ServerConfig, provider_id: str) -> Optional[RegistryProvider]:
    models = _registry_models(config, provider_id)
    if not models:
        return None
    try:
        info = get_provider(provider_id)
        label, default_model = info.label, info.default_model
    except KeyError:
        label, default_model = provider_id.replace("-", " ").title(), ""
    if config.model_id.startswith(f"{provider_id}:"):
        default_model = config.model_id
    if default_model not in {model.id for model in models}:
        default_model = models[0].id
    logo = {"gemini": "google", "grok": "xai"}.get(provider_id, provider_id)
    return RegistryProvider(id=provider_id, label=label, logo=f"https://models.dev/logos/{logo}.svg",
                            default_model=default_model, models=models)


def _registry_models(config: ServerConfig, provider_id: str) -> list[RegistryModel]:
    catalog = {model.full_id: model for model in config.registry.models(provider_id)}
    if config.supported_models:
        choices = [(m.slug, m.label) for m in config.supported_models if m.slug.startswith(f"{provider_id}:")]
    else:
        choices = [(slug, _model_label(model.id)) for slug, model in catalog.items()]
        if config.model_id.startswith(f"{provider_id}:") and config.model_id not in catalog:
            choices.append((config.model_id, _model_label(config.model_id.partition(":")[2])))
    return [RegistryModel(id=slug, label=label, thinking_levels=_thinking_levels(catalog.get(slug)),
                          context_window=(catalog[slug].context_limit or None) if slug in catalog else None)
            for slug, label in choices]


def _thinking_levels(model: Optional[ModelInfo]) -> list[ThinkingLevel]:
    if model is None:
        return []
    return ["none" if level == "off" else level for level, value in model.thinking_level_map if value is not None]


def _model_label(model_id: str) -> str:
    if model_id in _MODEL_LABELS:
        return _MODEL_LABELS[model_id]
    words = model_id.replace("-", " ").replace("_", " ").split()
    return " ".join(w.upper() if w.lower() in {"gpt", "o1", "o3", "o4"} else w.capitalize() for w in words)
