from __future__ import annotations

import os
from typing import Optional

from core_ai.models import list_models
from core_ai.providers.spec import PROVIDERS
from core_ai.registry import ModelRegistry

DEFAULT_MODELS = {spec.id: spec.default_model for spec in PROVIDERS}
_KNOWN_PROVIDERS = {spec.id for spec in PROVIDERS}

_MODEL_ENV = (
    "SYMPHONY_MODEL",
    "OPENAI_MODEL",
    "ANTHROPIC_MODEL",
    "GEMINI_MODEL",
    "GROK_MODEL",
    "XAI_MODEL",
    "OPENROUTER_MODEL",
    "VERCEL_MODEL",
    "AI_GATEWAY_MODEL",
    "OLLAMA_MODEL",
    "LOCAL_MODEL",
)


def default_model_id(registry: ModelRegistry, model_id: Optional[str] = None) -> str:
    selected = model_id
    if selected and ":" in selected:
        return _qualified_model_id(selected, registry.namespaces())
    if not selected:
        for name in _MODEL_ENV:
            value = os.getenv(name)
            if value:
                selected = value
                break
    namespaces = registry.namespaces()
    if selected:
        return _qualified_model_id(selected, namespaces)
    for provider, full_id in DEFAULT_MODELS.items():
        if provider not in namespaces:
            continue
        runtime = list_models(provider)
        if provider in {"openrouter", "vercel", "ollama", "local"} and runtime:
            return runtime[0].full_id
        return full_id
    raise RuntimeError("No model providers are registered")


def _split_known_provider(value: str) -> tuple[str | None, str]:
    raw = value.strip()
    provider, separator, model = raw.partition(":")
    if separator and provider in _KNOWN_PROVIDERS and model:
        return provider, model
    return None, raw


def _unqualified_model(value: str | None) -> str:
    raw = (value or "").strip()
    if not raw:
        return ""
    _provider, model = _split_known_provider(raw)
    return model


def _qualified_model_id(value: str, namespaces: tuple[str, ...]) -> str:
    provider, model = _split_known_provider(value)
    if provider is not None:
        return f"{provider}:{model}"
    fallback = (
        "openai" if "openai" in namespaces
        else namespaces[0] if namespaces
        else "openai"
    )
    return f"{fallback}:{model}"
