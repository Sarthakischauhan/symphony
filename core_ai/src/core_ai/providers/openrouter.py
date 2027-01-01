from __future__ import annotations

import os
from typing import Any, Dict, List, Optional

import httpx

from core_ai.providers.listing import (
    ListedModel,
    openai_compatible_model_ids,
    with_context_limits,
)
from core_ai.providers.openai import OpenAIProvider
from core_ai.providers.openai_compat import gateway_effort, openai_compat_base_url
from core_ai.types import Message

OPENROUTER_DEFAULT_BASE_URL = "https://openrouter.ai/api/v1"
OPENROUTER_DOCS_URL = "https://github.com/Sarthakischauhan/symphony"
DISCOVER_TIMEOUT = 8.0


class OpenRouterProvider(OpenAIProvider):
    include_stream_options = True
    max_tokens_field = "max_tokens"
    sends_prompt_cache_key = False
    replays_reasoning = True
    catalog_provider = "openrouter"

    def __init__(
        self,
        api_key: str,
        base_url: str = OPENROUTER_DEFAULT_BASE_URL,
        transport: Optional[httpx.AsyncBaseTransport] = None,
        extra_headers: Optional[dict[str, str]] = None,
        credential_refresher: Optional[Any] = None,
    ):
        headers = _attribution_headers()
        headers.update(extra_headers or {})
        super().__init__(
            api_key=api_key,
            base_url=openrouter_chat_base_url(base_url) or OPENROUTER_DEFAULT_BASE_URL,
            transport=transport,
            extra_headers=headers,
            credential_refresher=credential_refresher,
        )

    def _chat_cache_options(self, model_name: str) -> dict[str, Any]:
        if model_name.removeprefix("~").startswith("anthropic/"):
            return {"cache_control": {"type": "ephemeral"}}
        return {}

    def _chat_payload(self, model_name: str, messages: List[Message], *args: Any, **kwargs: Any) -> Dict[str, Any]:
        payload = super()._chat_payload(model_name, messages, *args, **kwargs)
        if model_name.removeprefix("~").startswith("qwen/"):
            payload["messages"] = _with_cache_markers(payload["messages"])
        return payload

    @staticmethod
    def _uses_chat_completions(model_name: str) -> bool:
        return True

    @staticmethod
    def _is_reasoning_model(model_name: str) -> bool:
        return True

    def _effort_value(self, model_name: str, requested: Optional[str]) -> Optional[str]:
        return gateway_effort(requested)

    async def generate_image(
        self,
        model_name: str,
        prompt: str,
        output_format: str = "png",
    ) -> tuple[bytes, str]:
        del model_name, prompt, output_format
        raise NotImplementedError("OpenRouterProvider does not support image generation")


def _with_cache_markers(messages: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Mark the system prompt and the end of the conversation, for models that cache only what is marked."""
    texts = [i for i, message in enumerate(messages) if message.get("content") and message["role"] != "assistant"]
    marked = {i for i in texts if messages[i]["role"] == "system"} | set(texts[-1:])
    return [_marked(message) if i in marked else message for i, message in enumerate(messages)]


def _marked(message: Dict[str, Any]) -> Dict[str, Any]:
    content = message["content"]
    parts = [{"type": "text", "text": content}] if isinstance(content, str) else list(content)
    return {**message, "content": [*parts[:-1], {**parts[-1], "cache_control": {"type": "ephemeral"}}]}


def openrouter_chat_base_url(value: str = "") -> str:
    return openai_compat_base_url(value, default=OPENROUTER_DEFAULT_BASE_URL)


def discover_openrouter_models(
    base_url: str = OPENROUTER_DEFAULT_BASE_URL,
    *,
    api_key: str,
    timeout: float = DISCOVER_TIMEOUT,
    transport: Optional[httpx.BaseTransport] = None,
) -> list[ListedModel]:
    chat_url = openrouter_chat_base_url(base_url)
    if not chat_url or not api_key:
        return []
    headers = {
        "Authorization": f"Bearer {api_key}",
        **_attribution_headers(),
    }
    try:
        with httpx.Client(transport=transport, timeout=timeout) as client:
            response = client.get(f"{chat_url}/models", headers=headers)
            response.raise_for_status()
            payload = response.json()
            return with_context_limits(openai_compatible_model_ids(payload), payload)
    except (httpx.HTTPError, ValueError, OSError):
        return []


def _attribution_headers() -> dict[str, str]:
    title = (os.getenv("OPENROUTER_TITLE") or "Symphony").strip() or "Symphony"
    referer = (
        os.getenv("OPENROUTER_HTTP_REFERER") or OPENROUTER_DOCS_URL
    ).strip() or OPENROUTER_DOCS_URL
    return {
        "HTTP-Referer": referer,
        "X-Title": title,
        "X-OpenRouter-Title": title,
    }
