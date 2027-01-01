from __future__ import annotations

import base64
from typing import Any, AsyncGenerator, Dict, List, Optional

import httpx

from core_ai.models import get_model
from core_ai.oauth.openai_codex import is_codex_base_url
from core_ai.providers.base import BaseProvider
from core_ai.providers.connection_pool import provider_client
from core_ai.providers.http import (
    ProviderAuthError,
    apply_refreshed_credentials,
    is_auth_failure,
    is_retryable_http_status,
    iter_sse_json,
    raise_if_request_too_large,
    stream_with_retries,
)
from core_ai.providers.openai_chat import (
    _ChatStreamParser,
    chat_messages,
    chat_payload,
    reasoning_replay_scope,
)
from core_ai.providers.openai_responses import (
    _ResponsesStreamParser,
    replay_scope,
    responses_input,
    responses_payload,
)
from core_ai.providers.openai_responses import (
    prompt_cache_key as prompt_cache_key,
)
from core_ai.providers.settings import apply_chat, apply_responses
from core_ai.types import Message, ModelSettings, StreamEvent

OPENAI_BASE_URL = "https://api.openai.com/v1"
_FORMAT_MEDIA = {"png": "image/png", "jpeg": "image/jpeg", "webp": "image/webp"}


class OpenAIProvider(BaseProvider):
    include_stream_options = True
    max_tokens_field = "max_completion_tokens"
    sends_prompt_cache_key = True
    replays_reasoning = False
    catalog_provider = "openai"

    def __init__(
        self,
        api_key: str,
        base_url: str = OPENAI_BASE_URL,
        transport: Optional[httpx.AsyncBaseTransport] = None,
        extra_headers: Optional[Dict[str, str]] = None,
        credential_refresher: Optional[Any] = None,
    ):
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self._client = provider_client(transport)
        self.extra_headers = dict(extra_headers or {})
        self.credential_refresher = credential_refresher
        self._request_headers: Dict[str, str] = {}

    async def stream(
        self,
        model_name: str,
        messages: List[Message],
        tools: Optional[List[Dict[str, Any]]] = None,
        max_output_tokens: Optional[int] = None,
        reasoning_effort: Optional[str] = None,
        extra_headers: Optional[Dict[str, str]] = None,
        settings: Optional[ModelSettings] = None,
    ) -> AsyncGenerator[StreamEvent, None]:
        request_headers = dict(extra_headers or {})
        once = (
            self._stream_responses
            if self._uses_codex_responses() or not self._uses_chat_completions(model_name)
            else self._stream_chat
        )

        async def attempt() -> AsyncGenerator[StreamEvent, None]:
            self._request_headers = request_headers
            try:
                async for event in once(
                    model_name, messages, tools, max_output_tokens, reasoning_effort, settings
                ):
                    yield event
            except Exception as exc:
                if not is_auth_failure(exc) or not self._refresh_credentials():
                    raise
                self._request_headers = request_headers
                async for event in once(
                    model_name, messages, tools, max_output_tokens, reasoning_effort, settings
                ):
                    yield event

        async for event in stream_with_retries(attempt):
            yield event

    async def aclose(self) -> None:
        await self._client.aclose()

    async def generate_image(
        self,
        model_name: str,
        prompt: str,
        output_format: str = "png",
    ) -> tuple[bytes, str]:
        model = (
            model_name
            if model_name.startswith(("gpt-image", "dall-e"))
            else "gpt-image-1"
        )
        body: Dict[str, Any] = {
            "model": model,
            "prompt": prompt,
            "n": 1,
            "size": "1024x1024",
        }
        if model.startswith("gpt-image"):
            body["output_format"] = output_format
        else:
            body["response_format"] = "b64_json"
        response = await self._client.post(
            f"{self.base_url}/images/generations",
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
                **self.extra_headers,
            },
            json=body,
            timeout=120.0,
        )
        if response.status_code >= 400:
            raise_if_request_too_large(response)
            raise RuntimeError(_http_error(response))
        payload = response.json()
        data = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(data, list) or not data:
            raise RuntimeError("provider returned no image data")
        item = data[0] if isinstance(data[0], dict) else {}
        encoded = item.get("b64_json")
        media_type = _FORMAT_MEDIA.get(output_format, "image/png")
        if encoded:
            return base64.b64decode(encoded), media_type
        url = str(item.get("url") or "")
        if not url:
            raise RuntimeError("provider returned no image data")
        downloaded = await self._client.get(url, timeout=120.0)
        if downloaded.status_code >= 400:
            raise RuntimeError(_http_error(downloaded))
        return downloaded.content, media_type

    def _refresh_credentials(self) -> bool:
        refresher = self.credential_refresher
        if refresher is None:
            return False
        try:
            refreshed = refresher(self)
        except Exception:
            return False
        return apply_refreshed_credentials(self, refreshed)

    def _reasoning_scope(self, model_name: str) -> Optional[str]:
        return reasoning_replay_scope(self.base_url, model_name) if self.replays_reasoning else None

    def _chat_cache_options(self, model_name: str) -> Dict[str, Any]:
        return {}

    def _chat_payload(
        self,
        model_name: str,
        messages: List[Message],
        tools: Optional[List[Dict[str, Any]]] = None,
        max_output_tokens: Optional[int] = None,
        reasoning_effort: Optional[str] = None,
        settings: Optional[ModelSettings] = None,
    ) -> Dict[str, Any]:
        effort = (
            self._effort_value(model_name, reasoning_effort)
            if self._is_reasoning_model(model_name)
            else None
        )
        cache_key = (
            prompt_cache_key(model_name, messages, tools)
            if self.sends_prompt_cache_key
            else None
        )
        payload = chat_payload(
            model_name,
            messages,
            tools=tools,
            max_output_tokens=max_output_tokens,
            max_tokens_field=self.max_tokens_field,
            include_stream_options=self.include_stream_options,
            reasoning_effort=effort,
            cache_key=cache_key,
            cache_options=self._chat_cache_options(model_name),
            reasoning_scope=self._reasoning_scope(model_name),
        )
        return apply_chat(payload, settings)

    async def _stream_chat(
        self,
        model_name: str,
        messages: List[Message],
        tools: Optional[List[Dict[str, Any]]] = None,
        max_output_tokens: Optional[int] = None,
        reasoning_effort: Optional[str] = None,
        settings: Optional[ModelSettings] = None,
    ) -> AsyncGenerator[StreamEvent, None]:
        payload = self._chat_payload(
            model_name, messages, tools, max_output_tokens, reasoning_effort, settings
        )
        parser = _ChatStreamParser(self._reasoning_scope(model_name))
        async with self._client.stream(
            "POST",
            f"{self.base_url}/chat/completions",
            json=payload,
            headers=self._headers,
            timeout=60.0,
        ) as response:
            await _raise_if_http_error(response)
            async for data in iter_sse_json(response):
                for event in parser.feed(data):
                    yield event
        for event in parser.finish():
            yield event

    async def _stream_responses(
        self,
        model_name: str,
        messages: List[Message],
        tools: Optional[List[Dict[str, Any]]] = None,
        max_output_tokens: Optional[int] = None,
        reasoning_effort: Optional[str] = None,
        settings: Optional[ModelSettings] = None,
    ) -> AsyncGenerator[StreamEvent, None]:
        codex = self._uses_codex_responses()
        if codex:
            self._require_chatgpt_account_id()
        cache_key = prompt_cache_key(model_name, messages, tools)
        effort = self._effort_value(model_name, reasoning_effort)
        scope = (
            replay_scope(
                self.base_url,
                self.extra_headers.get("ChatGPT-Account-Id"),
                cache_key,
                effort,
            )
            if codex or self._replays_openai_reasoning(model_name)
            else None
        )
        payload, input_items = responses_payload(
            model_name,
            messages,
            tools=tools,
            max_output_tokens=max_output_tokens,
            is_reasoning=self._is_reasoning_model(model_name),
            reasoning_effort=effort,
            codex=codex,
            scope=scope,
            cache_key=cache_key if self.sends_prompt_cache_key else None,
        )
        parser = _ResponsesStreamParser(replay_scope=scope, input_items=input_items)
        async with self._client.stream(
            "POST",
            f"{self.base_url}/responses",
            json=apply_responses(payload, settings),
            headers=self._headers,
            timeout=60.0,
        ) as response:
            await _raise_if_http_error(response)
            async for data in iter_sse_json(response):
                for event in parser.feed(data):
                    yield event
        for event in parser.finish():
            yield event

    @property
    def _headers(self) -> Dict[str, str]:
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Accept": "text/event-stream",
            "Content-Type": "application/json",
        }
        headers.update(self.extra_headers)
        headers.update(self._request_headers)
        return headers

    def _replays_openai_reasoning(self, model_name: str) -> bool:
        return self.base_url == OPENAI_BASE_URL and self._is_reasoning_model(model_name)

    def _uses_codex_responses(self) -> bool:
        return is_codex_base_url(self.base_url) or bool(
            self.extra_headers.get("ChatGPT-Account-Id")
        )

    def _require_chatgpt_account_id(self) -> None:
        if not (self.extra_headers.get("ChatGPT-Account-Id") or "").strip():
            raise RuntimeError("Codex requests require the ChatGPT-Account-Id header")

    @staticmethod
    def _uses_chat_completions(model_name: str) -> bool:
        model = get_model("openai", model_name)
        if model is not None:
            return model.api == "chat_completions"
        return model_name.startswith(("o1", "o3", "o4"))

    @staticmethod
    def _is_reasoning_model(model_name: str) -> bool:
        model = get_model("openai", model_name)
        return model is not None and model.reasoning

    def _effort_value(self, model_name: str, requested: Optional[str]) -> Optional[str]:
        wanted = requested or "medium"
        model = get_model(self.catalog_provider, model_name)
        if model is None or not model.thinking_level_map:
            return wanted
        levels = dict(model.thinking_level_map)
        if wanted in levels:
            return levels[wanted]
        return wanted if wanted in levels.values() else None

    @staticmethod
    def _chat_messages(messages: List[Message]) -> List[Dict[str, Any]]:
        return chat_messages(messages)

    @staticmethod
    def _responses_input(
        messages: List[Message],
        *,
        codex: bool = False,
        replay_scope: Optional[str] = None,
    ) -> tuple[List[Dict[str, Any]], str]:
        return responses_input(messages, codex=codex, replay_scope=replay_scope)


def _http_error(response: httpx.Response) -> str:
    try:
        payload = response.json()
    except ValueError:
        payload = None
    if isinstance(payload, dict):
        error = payload.get("error")
        if isinstance(error, dict) and error.get("message"):
            return str(error["message"])
        if isinstance(error, str) and error:
            return error
        detail = payload.get("detail")
        if isinstance(detail, str) and detail:
            return detail
    return (response.text or "").strip() or f"HTTP {response.status_code}"


async def _raise_if_http_error(response: httpx.Response) -> None:
    if response.status_code < 400:
        return
    await response.aread()
    raise_if_request_too_large(response)
    detail = _http_error(response)
    if response.status_code in {401, 403}:
        raise ProviderAuthError(detail, status_code=response.status_code)
    if is_retryable_http_status(response.status_code):
        raise httpx.HTTPStatusError(
            detail,
            request=response.request,
            response=response,
        )
    raise RuntimeError(detail)
