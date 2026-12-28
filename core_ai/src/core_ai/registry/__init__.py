from __future__ import annotations

from typing import Any, AsyncGenerator, Dict, List, Optional

from core_ai.models import ModelInfo, list_models, register_model, unregister_model
from core_ai.providers.base import BaseProvider
from core_ai.registry.images import _IMAGE_MODELS as _IMAGE_MODELS
from core_ai.registry.images import generate_image
from core_ai.types import Message, ModelSettings, StreamEvent

__all__ = ["ModelRegistry"]


class ModelRegistry:
    def __init__(self):
        self._providers: Dict[str, BaseProvider] = {}

    def register(self, namespace: str, provider: BaseProvider):
        self._providers[namespace] = provider

    async def aclose(self) -> None:
        for provider in self._providers.values():
            await provider.aclose()

    def namespaces(self) -> tuple[str, ...]:
        return tuple(self._providers)

    def register_model(self, model: ModelInfo) -> None:
        register_model(model)

    def unregister_model(self, provider: str, model_id: str) -> None:
        unregister_model(provider, model_id)

    def models(self, provider: str | None = None) -> tuple[ModelInfo, ...]:
        return list_models(provider)

    async def stream(
        self,
        model_id: str,
        messages: List[Message],
        tools: List[Dict[str, Any]] = [],
        max_output_tokens: Optional[int] = None,
        reasoning_effort: Optional[str] = None,
        extra_headers: Optional[Dict[str, str]] = None,
        settings: Optional[ModelSettings] = None,
    ) -> AsyncGenerator[StreamEvent, None]:
        if ":" not in model_id:
            raise ValueError("model_id must be in format 'provider:model_name'")

        provider_name, model_name = model_id.split(":", 1)

        if provider_name not in self._providers:
            raise KeyError(f"Provider '{provider_name}' not registered.")

        provider = self._providers[provider_name]

        if settings is not None and max_output_tokens is None:
            max_output_tokens = settings.max_output_tokens
        stream_options: Dict[str, Any] = {"max_output_tokens": max_output_tokens}
        if settings is not None:
            stream_options["settings"] = settings
        if reasoning_effort is not None:
            stream_options["reasoning_effort"] = reasoning_effort
        if extra_headers:
            stream_options["extra_headers"] = extra_headers
        async for event in provider.stream(
            model_name,
            messages,
            tools,
            **stream_options,
        ):
            yield event

    async def generate_image(
        self,
        prompt: str,
        *,
        output_format: str = "png",
        model_id: Optional[str] = None,
    ) -> tuple[bytes, str]:
        return await generate_image(
            self._providers,
            prompt,
            output_format=output_format,
            model_id=model_id,
        )
