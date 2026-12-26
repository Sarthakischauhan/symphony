from __future__ import annotations

import os
import uuid
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Dict, List, Optional

from core_ai.registry import ModelRegistry
from fastapi import Request

from core_harness import (
    Addon,
    HarnessConfig,
    Persistence,
    PersistenceAddon,
    SubagentAddon,
    Tool,
    compaction_from_config,
)
from core_server.catalog import SupportedModel, is_accepted_model, model_registry_response
from core_server.models import (
    AnswerRequest,
    ModelRegistryResponse,
    RegistryModel,
    RegistryProvider,
    RunAccepted,
    RunContext,
    RunInterrupted,
    RunRequest,
    RunStatus,
    RunStatusResponse,
    RunSubmission,
    ThinkingLevel,
)

DEFAULT_SYSTEM_PROMPT = "You are a helpful agent."
_MODEL_ENV = ("SYMPHONY_MODEL", "OPENAI_MODEL", "ANTHROPIC_MODEL", "GEMINI_MODEL", "GROK_MODEL", "XAI_MODEL",
              "OPENROUTER_MODEL", "VERCEL_MODEL", "AI_GATEWAY_MODEL", "OLLAMA_MODEL", "LOCAL_MODEL")

AddonFactory = Callable[[RunContext], Addon]
SubagentFactory = Callable[[RunContext], SubagentAddon]
RunContextResolver = Callable[[Request, Optional[str]], Awaitable[RunContext]]
RunAuthorizer = Callable[[Request, RunContext], Awaitable[bool]]


async def anonymous_run_context(request: Request, requested_session_id: Optional[str]) -> RunContext:
    return RunContext(session_id=requested_session_id or str(uuid.uuid4()))


async def allow_run_access(request: Request, context: RunContext) -> bool:
    return True


@dataclass
class ServerConfig:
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
        self.supported_models = list(self.supported_models or [])
        self.tools = list(self.tools or [])
        self.addon_factories = list(self.addon_factories or [])
        self.cors_origins = list(self.cors_origins or [])
        slugs = [model.slug for model in self.supported_models]
        if len(slugs) != len(set(slugs)):
            raise ValueError("supported model slugs must be unique")
        if slugs and self.model_id not in slugs:
            raise ValueError("model_id must be present in supported_models")
        for name, value in (
            ("max_turns", self.max_turns),
            ("compaction_keep_recent_tools", self.compaction_keep_recent_tools),
            ("max_parallel_tool_calls", self.max_parallel_tool_calls),
            ("max_request_bytes", self.max_request_bytes),
            ("max_message_chars", self.max_message_chars),
            ("max_history_messages", self.max_history_messages),
            ("max_history_chars", self.max_history_chars),
        ):
            if value <= 0:
                raise ValueError(f"{name} must be positive")
        if self.spawn_max_turns is not None and self.spawn_max_turns <= 0:
            raise ValueError("spawn_max_turns must be positive")
        if self.max_spawn_depth < 0:
            raise ValueError("max_spawn_depth must be non-negative")

    def to_harness_config(self) -> HarnessConfig:
        values: dict[str, Any] = {
            "max_turns": self.max_turns,
            "max_tool_calls": self.max_tool_calls,
            "max_runtime_seconds": self.max_runtime_seconds,
            "max_tokens": self.max_tokens,
            "context_warn_threshold": self.context_warn_threshold,
            "context_compact_ratio": self.context_compact_ratio,
            "tool_result_max_chars": self.tool_result_max_chars,
            "context_target_tokens": self.context_target_tokens,
            "compaction_keep_recent_tools": self.compaction_keep_recent_tools,
            "max_spawn_depth": self.max_spawn_depth,
            "spawn_max_turns": self.spawn_max_turns,
            "max_parallel_tool_calls": self.max_parallel_tool_calls,
        }
        if self.context_limits is not None:
            values["context_limits"] = self.context_limits
        return HarnessConfig(**values)

    def addons_for_run(self, context: RunContext) -> list[Addon]:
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
    if registry is None:
        from core_ai.providers.factory import build_default_registry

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
    from core_ai.providers.model_ids import default_model_id

    try:
        return default_model_id(registry)
    except RuntimeError:
        return "openai:gpt-5.6-luna"


__all__ = [
    "AddonFactory",
    "AnswerRequest",
    "DEFAULT_SYSTEM_PROMPT",
    "ModelRegistryResponse",
    "RegistryModel",
    "RegistryProvider",
    "RunAccepted",
    "RunAuthorizer",
    "RunContext",
    "RunContextResolver",
    "RunInterrupted",
    "RunRequest",
    "RunStatus",
    "RunStatusResponse",
    "RunSubmission",
    "ServerConfig",
    "SubagentFactory",
    "SupportedModel",
    "ThinkingLevel",
    "allow_run_access",
    "anonymous_run_context",
    "build_config",
    "is_accepted_model",
    "model_registry_response",
]
