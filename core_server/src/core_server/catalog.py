from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Optional

from core_ai.models import ModelInfo
from core_ai.providers.credentials import get_provider

from core_server.models import ModelRegistryResponse, RegistryModel, RegistryProvider, ThinkingLevel

if TYPE_CHECKING:
    from core_server.config import ServerConfig

_MODEL_LABELS = {"gpt-4.1": "GPT-4.1", "claude-3-7-sonnet-20250219": "Claude 3.7 Sonnet"}


@dataclass(frozen=True)
class SupportedModel:
    slug: str
    label: str = ""

    def __post_init__(self) -> None:
        slug = self.slug.strip()
        if not slug:
            raise ValueError("model slug must not be empty")
        object.__setattr__(self, "slug", slug)
        object.__setattr__(self, "label", self.label.strip() or slug)


def is_accepted_model(config: ServerConfig, model_id: str) -> bool:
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
