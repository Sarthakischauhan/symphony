"""Provider-neutral model access: content, model catalog and provider registry.

Every export loads on first use, so ``import core_ai`` imports neither
pydantic (``core_ai.types``) nor httpx or any provider module, and a caller
that needs one name (``has_configured_provider``) loads only its module.
"""

from __future__ import annotations

from importlib import import_module
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from core_ai.image_size import image_dimensions
    from core_ai.content import (
        IMAGE_MIME_BY_SUFFIX,
        estimate_content_tokens,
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
    from core_ai.types import Content, Message, StreamEvent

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
    "Content": "core_ai.types",
    "IMAGE_MIME_BY_SUFFIX": "core_ai.content",
    "estimate_content_tokens": "core_ai.content",
    "image_dimensions": "core_ai.image_size",
    "image_part": "core_ai.content",
    "image_part_from_bytes": "core_ai.content",
    "normalize_content": "core_ai.content",
    "sniff_image_media_type": "core_ai.content",
    "split_text_and_images": "core_ai.content",
    "text_from_content": "core_ai.content",
    "to_anthropic_blocks": "core_ai.content",
    "to_gemini_parts": "core_ai.content",
    "to_openai_chat_content": "core_ai.content",
    "to_openai_responses_content": "core_ai.content",
    "ModelAPI": "core_ai.models",
    "ModelCatalog": "core_ai.models",
    "ModelInfo": "core_ai.models",
    "get_model": "core_ai.models",
    "list_models": "core_ai.models",
    "BaseProvider": "core_ai.providers.base",
    "PROVIDERS": "core_ai.providers.catalog",
    "MissingProviderCredentials": "core_ai.providers.catalog",
    "ProviderSpec": "core_ai.providers.catalog",
    "configured_provider_ids": "core_ai.providers.catalog",
    "find_provider": "core_ai.providers.catalog",
    "get_provider": "core_ai.providers.catalog",
    "has_configured_provider": "core_ai.providers.catalog",
    "provider_is_configured": "core_ai.providers.catalog",
    "ModelRegistry": "core_ai.registry",
    "Message": "core_ai.types",
    "StreamEvent": "core_ai.types",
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
