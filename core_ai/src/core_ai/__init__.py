"""Provider-neutral model access: content, model catalog and provider registry.

Provider classes and ``build_default_registry`` load on first use, so
``import core_ai`` does not import httpx or any provider module.
"""

from __future__ import annotations

from importlib import import_module
from typing import TYPE_CHECKING, Any

from core_ai.content import (
    Content,
    IMAGE_MIME_BY_SUFFIX,
    estimate_content_tokens,
    image_dimensions,
    image_part,
    image_part_from_bytes,
    normalize_content,
    sniff_image_media_type,
    split_text_and_images,
    text_from_content,
    to_anthropic_blocks,
    to_gemini_parts,
    to_openai_chat_content,
    to_openai_responses_content,
)
from core_ai.models import ModelAPI, ModelCatalog, ModelInfo, get_model, list_models
from core_ai.providers.base import BaseProvider
from core_ai.providers.catalog import (
    PROVIDERS,
    MissingProviderCredentials,
    ProviderSpec,
    configured_provider_ids,
    find_provider,
    get_provider,
    has_configured_provider,
    provider_is_configured,
)
from core_ai.registry import ModelRegistry
from core_ai.types import Message, StreamEvent

if TYPE_CHECKING:
    from core_ai.providers.anthropic import AnthropicProvider
    from core_ai.providers.defaults import build_default_registry, default_model_id
    from core_ai.providers.gemini import GeminiProvider
    from core_ai.providers.grok import GrokProvider
    from core_ai.providers.local import LocalProvider
    from core_ai.providers.ollama import OllamaProvider
    from core_ai.providers.openai import OpenAIProvider
    from core_ai.providers.openrouter import OpenRouterProvider
    from core_ai.providers.vercel import VercelProvider

_LAZY_EXPORTS = {
    "AnthropicProvider": "core_ai.providers.anthropic",
    "GeminiProvider": "core_ai.providers.gemini",
    "GrokProvider": "core_ai.providers.grok",
    "LocalProvider": "core_ai.providers.local",
    "OllamaProvider": "core_ai.providers.ollama",
    "OpenAIProvider": "core_ai.providers.openai",
    "OpenRouterProvider": "core_ai.providers.openrouter",
    "VercelProvider": "core_ai.providers.vercel",
    "build_default_registry": "core_ai.providers.defaults",
    "default_model_id": "core_ai.providers.defaults",
}

__all__ = [
    "AnthropicProvider",
    "BaseProvider",
    "Content",
    "GeminiProvider",
    "GrokProvider",
    "IMAGE_MIME_BY_SUFFIX",
    "LocalProvider",
    "Message",
    "MissingProviderCredentials",
    "ModelAPI",
    "ModelCatalog",
    "ModelInfo",
    "ModelRegistry",
    "OllamaProvider",
    "OpenAIProvider",
    "OpenRouterProvider",
    "PROVIDERS",
    "ProviderSpec",
    "StreamEvent",
    "VercelProvider",
    "build_default_registry",
    "configured_provider_ids",
    "default_model_id",
    "estimate_content_tokens",
    "find_provider",
    "get_model",
    "get_provider",
    "has_configured_provider",
    "image_dimensions",
    "image_part",
    "image_part_from_bytes",
    "list_models",
    "normalize_content",
    "provider_is_configured",
    "sniff_image_media_type",
    "split_text_and_images",
    "text_from_content",
    "to_anthropic_blocks",
    "to_gemini_parts",
    "to_openai_chat_content",
    "to_openai_responses_content",
]


def __getattr__(name: str) -> Any:
    source = _LAZY_EXPORTS.get(name)
    if source is None:
        raise AttributeError(f"module 'core_ai' has no attribute {name!r}")
    value = vars(import_module(source))[name]
    globals()[name] = value
    return value
