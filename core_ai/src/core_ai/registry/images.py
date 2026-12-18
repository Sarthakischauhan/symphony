from __future__ import annotations

from typing import Mapping, Optional

from core_ai.providers.base import BaseProvider

_IMAGE_MODELS = {
    "openai": "gpt-image-1",
    "gemini": "gemini-3.1-flash-image",
}


async def generate_image(
    providers: Mapping[str, BaseProvider],
    prompt: str,
    *,
    output_format: str = "png",
    model_id: Optional[str] = None,
) -> tuple[bytes, str]:
    errors: list[str] = []
    tried: set[str] = set()
    if model_id and ":" in model_id:
        provider_name, model_name = model_id.split(":", 1)
        if provider_name in providers:
            tried.add(provider_name)
            try:
                return await providers[provider_name].generate_image(
                    model_name, prompt, output_format
                )
            except NotImplementedError as exc:
                errors.append(str(exc))
    for name, provider in providers.items():
        if name in tried:
            continue
        model_name = _IMAGE_MODELS.get(name, name)
        try:
            return await provider.generate_image(model_name, prompt, output_format)
        except NotImplementedError as exc:
            errors.append(str(exc))
    detail = errors[0] if errors else "no image-capable provider is registered"
    raise RuntimeError(
        f"image generation requires an OpenAI or Gemini provider ({detail})"
    )
