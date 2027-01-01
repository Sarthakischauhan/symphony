from __future__ import annotations

import os

from core_ai.models import ModelInfo, list_models, register_model, unregister_model
from core_ai.providers.listing import ListedModel, upstream_context_limit
from core_ai.providers.model_ids import _unqualified_model
from core_ai.providers.spec import ProviderSpec


def _refresh_runtime_models(spec: ProviderSpec, base_url: str, api_key: str) -> None:
    if spec.id == "ollama":
        from core_ai.providers.ollama import discover_ollama_models

        discovered = [ListedModel(model_id) for model_id in discover_ollama_models(base_url)]
        preferred = _unqualified_model(os.getenv("OLLAMA_MODEL"))
        _replace_runtime_models(spec.id, _merge_models(preferred, discovered))
        return
    if spec.id == "local":
        from core_ai.providers.local import discover_local_models

        discovered = [ListedModel(model_id) for model_id in discover_local_models(base_url, api_key=api_key)]
        preferred = _unqualified_model(os.getenv("LOCAL_MODEL"))
        _replace_runtime_models(spec.id, _merge_models(preferred, discovered))
        return
    if spec.id == "openrouter":
        from core_ai.providers.openrouter import discover_openrouter_models

        discovered = discover_openrouter_models(base_url, api_key=api_key)
        preferred = _unqualified_model(os.getenv("OPENROUTER_MODEL")) or "openai/gpt-4o"
        _replace_runtime_models(spec.id, _merge_models(preferred, discovered))
        return
    if spec.id == "vercel":
        from core_ai.providers.vercel import discover_vercel_models

        discovered = discover_vercel_models(base_url, api_key=api_key)
        preferred = (
            _unqualified_model(os.getenv("VERCEL_MODEL"))
            or _unqualified_model(os.getenv("AI_GATEWAY_MODEL"))
            or "openai/gpt-4o"
        )
        _replace_runtime_models(spec.id, _merge_models(preferred, discovered))


def _replace_runtime_models(provider: str, models: list[ListedModel]) -> None:
    for existing in list_models(provider):
        unregister_model(provider, existing.id)
    for model in models:
        register_model(
            ModelInfo(
                id=model.id,
                provider=provider,
                api="chat_completions",
                reasoning=model.reasoning,
                thinking_level_map=model.thinking_level_map,
                context_limit=model.context_limit or upstream_context_limit(model.id),
                price=model.price,
            )
        )


def _merge_models(preferred: str, discovered: list[ListedModel]) -> list[ListedModel]:
    listed = {model.id: model for model in discovered}
    models: list[ListedModel] = []
    if preferred:
        models.append(listed.get(preferred, ListedModel(preferred)))
    models.extend(model for model in discovered if model.id != preferred)
    return models
