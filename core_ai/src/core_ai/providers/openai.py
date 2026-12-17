import base64
import hashlib
import json
from typing import Any, AsyncGenerator, Dict, List, Optional

import httpx

from core_ai.content import split_text_and_images, text_from_content, to_openai_chat_content, to_openai_responses_content
from core_ai.models import get_model
from core_ai.oauth.openai_codex import is_codex_base_url
from core_ai.providers.base import BaseProvider
from core_ai.providers.connection_pool import provider_client
from core_ai.providers.http import (
    apply_refreshed_credentials,
    is_auth_failure,
    is_retryable_http_status,
    iter_sse_json,
    stream_with_retries,
    raise_if_request_too_large,
)
from core_ai.types import Message, StreamEvent


_FORMAT_MEDIA = {"png": "image/png", "jpeg": "image/jpeg", "webp": "image/webp"}
_MISSING_TOOL_OUTPUT = "No tool output was recorded for this function call."


def openai_compat_base_url(value: str, *, default: str = "") -> str:
    """Normalize a host or URL to an OpenAI-compatible `.../v1` base."""
    raw = (value or "").strip() or (default or "").strip()
    if not raw:
        return ""
    if "://" not in raw:
        raw = f"http://{raw}"
    raw = raw.rstrip("/")
    if raw.endswith("/v1"):
        return raw
    return f"{raw}/v1"


class OpenAIProvider(BaseProvider):
    """OpenAI chat-completions, responses, and image generation."""

    include_stream_options = True
    max_tokens_field = "max_completion_tokens"
    # OpenAI routes requests with the same ``prompt_cache_key`` to the same
    # prompt cache. Compatible servers that don't document it leave this off.
    sends_prompt_cache_key = True
    # Catalog provider whose reasoning flag and effort levels apply.
    catalog_provider = "openai"

    def __init__(
        self,
        api_key: str,
        base_url: str = "https://api.openai.com/v1",
        transport: Optional[httpx.AsyncBaseTransport] = None,
        extra_headers: Optional[Dict[str, str]] = None,
        credential_refresher: Optional[Any] = None,
    ):
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        # One client per provider, so back-to-back requests reuse a pooled
        # connection instead of a new TCP and TLS handshake each time.
        self._client = provider_client(transport)
        self.extra_headers = dict(extra_headers or {})
        self.credential_refresher = credential_refresher

    async def stream(
        self,
        model_name: str,
        messages: List[Message],
        tools: Optional[List[Dict[str, Any]]] = None,
        max_output_tokens: Optional[int] = None,
        reasoning_effort: Optional[str] = None,
        extra_headers: Optional[Dict[str, str]] = None,
    ) -> AsyncGenerator[StreamEvent, None]:
        self._request_headers = dict(extra_headers or {})
        once = (
            self._stream_responses
            if self._uses_codex_responses() or not self._uses_chat_completions(model_name)
            else self._stream_chat
        )
        async def attempt() -> AsyncGenerator[StreamEvent, None]:
            try:
                async for event in once(
                    model_name, messages, tools, max_output_tokens, reasoning_effort
                ):
                    yield event
            except Exception as exc:
                if not is_auth_failure(exc) or not self._refresh_credentials():
                    raise
                async for event in once(
                    model_name, messages, tools, max_output_tokens, reasoning_effort
                ):
                    yield event

        async for event in stream_with_retries(attempt):
            yield event

    def _refresh_credentials(self) -> bool:
        """Replace a rejected bearer token before the request is sent again."""
        refresher = self.credential_refresher
        if refresher is None:
            return False
        try:
            refreshed = refresher(self)
        except Exception:
            return False
        return apply_refreshed_credentials(self, refreshed)

    async def aclose(self) -> None:
        await self._client.aclose()


    def _chat_cache_options(self, model_name: str) -> Dict[str, Any]:
        return {}

    async def _stream_chat(
        self,
        model_name: str,
        messages: List[Message],
        tools: Optional[List[Dict[str, Any]]] = None,
        max_output_tokens: Optional[int] = None,
        reasoning_effort: Optional[str] = None,
    ) -> AsyncGenerator[StreamEvent, None]:
        payload: Dict[str, Any] = {
            "model": model_name,
            "stream": True,
            "messages": self._chat_messages(messages),
        }
        if self.include_stream_options:
            payload["stream_options"] = {"include_usage": True}
        if tools:
            payload["tools"] = [{"type": "function", "function": tool} for tool in tools]
        if max_output_tokens is not None:
            payload[self.max_tokens_field] = max_output_tokens
        if self._is_reasoning_model(model_name):
            effort = self._effort_value(model_name, reasoning_effort)
            if effort is not None:
                payload["reasoning_effort"] = effort
        if self.sends_prompt_cache_key:
            payload["prompt_cache_key"] = prompt_cache_key(model_name, messages, tools)
        payload.update(self._chat_cache_options(model_name))

        async with self._client.stream(
            "POST",
            f"{self.base_url}/chat/completions",
            json=payload,
            headers=self._headers,
            timeout=60.0,
        ) as response:
            await _raise_if_http_error(response)
            async for data in iter_sse_json(response):
                usage = data.get("usage")
                if usage:
                    # OpenAI nests this under completion_tokens_details. xAI's
                    # compatible API has returned it both there and as a
                    # top-level field across model/API versions, so accept
                    # both forms (and its older thinking_tokens spelling).
                    details = usage.get("completion_tokens_details") or {}
                    reasoning_tokens = (
                        details.get("reasoning_tokens")
                        or details.get("thinking_tokens")
                        or usage.get("reasoning_tokens")
                        or usage.get("thinking_tokens")
                    )
                    prompt_details = usage.get("prompt_tokens_details") or {}
                    cache_read = prompt_details.get("cached_tokens")
                    if cache_read is None:
                        # DeepSeek also exposes cache hits directly on usage.
                        cache_read = usage.get("prompt_cache_hit_tokens")
                    yield StreamEvent(
                        type="usage",
                        prompt_tokens=usage.get("prompt_tokens"),
                        cache_read_tokens=cache_read,
                        cache_write_tokens=prompt_details.get("cache_write_tokens"),
                        completion_tokens=usage.get("completion_tokens"),
                        reasoning_tokens=reasoning_tokens,
                        total_tokens=usage.get("total_tokens"),
                    )
                if not data.get("choices"):
                    continue
                delta = data["choices"][0].get("delta", {})
                index = data["choices"][0].get("index", 0)
                reasoning = delta.get("reasoning_content")
                if reasoning is None:
                    reasoning = delta.get("thinking")
                if reasoning is not None:
                    yield StreamEvent(
                        type="reasoning_delta", content_index=index, delta=reasoning
                    )
                if delta.get("content") is not None:
                    yield StreamEvent(type="text_delta", content_index=index, delta=delta["content"])
                for tool_call in delta.get("tool_calls", []):
                    tool_index = tool_call.get("index", 0)
                    function = tool_call.get("function", {})
                    if "name" in function:
                        yield StreamEvent(
                            type="toolcall_start",
                            content_index=tool_index,
                            tool_call_id=tool_call.get("id"),
                            tool_name=function["name"],
                        )
                    if "arguments" in function:
                        yield StreamEvent(
                            type="toolcall_delta",
                            content_index=tool_index,
                            delta=function["arguments"],
                        )
        yield StreamEvent(type="done", content_index=0)

    async def _stream_responses(
        self,
        model_name: str,
        messages: List[Message],
        tools: Optional[List[Dict[str, Any]]] = None,
        max_output_tokens: Optional[int] = None,
        reasoning_effort: Optional[str] = None,
    ) -> AsyncGenerator[StreamEvent, None]:
        codex = self._uses_codex_responses()
        if codex:
            self._require_chatgpt_account_id()
        cache_key = prompt_cache_key(model_name, messages, tools)
        # Opaque reasoning is account-, model- and prefix-specific. Never replay
        # it after a model/account switch, changed instructions or tool schema.
        replay_scope = hashlib.sha256(json.dumps([
            self.base_url, self.extra_headers.get("ChatGPT-Account-Id"), cache_key,
            self._effort_value(model_name, reasoning_effort),
        ]).encode()).hexdigest() if codex else None
        input_items, instructions = self._responses_input(messages, codex=codex, replay_scope=replay_scope)
        payload: Dict[str, Any] = {
            "model": model_name,
            "stream": True,
            "input": input_items,
        }
        if codex:
            payload["store"] = False
            payload["include"] = ["reasoning.encrypted_content"]
            if instructions:
                payload["instructions"] = instructions
        if self._is_reasoning_model(model_name):
            # OpenAI exposes a reasoning *summary*, not private chain of
            # thought. Request the detailed form so the UI receives more than
            # a one-line heading when the model supports it.
            reasoning: Dict[str, Any] = {"summary": "detailed"}
            effort = self._effort_value(model_name, reasoning_effort)
            if effort is not None:
                reasoning["effort"] = effort
            payload["reasoning"] = reasoning
        if max_output_tokens is not None and not codex:
            payload["max_output_tokens"] = max_output_tokens
        if tools:
            payload["tools"] = [{"type": "function", **tool} for tool in tools]
        if self.sends_prompt_cache_key:
            payload["prompt_cache_key"] = cache_key

        tool_indexes: Dict[str, int] = {}
        tool_ids: Dict[str, str] = {}
        tool_names: Dict[str, str] = {}
        async with self._client.stream(
            "POST", f"{self.base_url}/responses", json=payload,
            headers=self._headers, timeout=60.0,
        ) as response:
            await _raise_if_http_error(response)
            async for data in iter_sse_json(response):
                event_type = data.get("type")
                if event_type == "response.reasoning_summary_text.delta":
                    yield StreamEvent(
                        type="reasoning_delta",
                        content_index=data.get("summary_index", 0),
                        delta=data.get("delta", ""),
                    )
                elif event_type == "response.output_text.delta":
                    yield StreamEvent(
                        type="text_delta",
                        content_index=data.get("content_index", 0),
                        delta=data.get("delta", ""),
                    )
                elif event_type == "response.output_item.added":
                    item = data.get("item") or {}
                    if item.get("type") == "function_call":
                        item_id = str(item.get("id") or "")
                        index = int(data.get("output_index", 0))
                        tool_indexes[item_id] = index
                        tool_ids[item_id] = str(item.get("call_id") or item_id)
                        tool_names[item_id] = str(item.get("name") or "")
                        yield StreamEvent(
                            type="toolcall_start",
                            content_index=index,
                            tool_call_id=tool_ids[item_id],
                            tool_name=item.get("name"),
                        )
                elif event_type == "response.function_call_arguments.delta":
                    item_id = str(data.get("item_id") or "")
                    yield StreamEvent(
                        type="toolcall_delta",
                        content_index=tool_indexes.get(item_id, int(data.get("output_index", 0))),
                        tool_call_id=tool_ids.get(item_id),
                        delta=data.get("delta", ""),
                    )
                elif event_type == "response.function_call_arguments.done":
                    # The done event carries the authoritative complete JSON.
                    # Some gateways omit or truncate delta events, so use it
                    # when available as a replacement, not an appended fragment.
                    item_id = str(data.get("item_id") or "")
                    arguments = data.get("arguments")
                    if isinstance(arguments, str):
                        yield StreamEvent(
                            type="toolcall_arguments",
                            content_index=tool_indexes.get(item_id, int(data.get("output_index", 0))),
                            tool_call_id=tool_ids.get(item_id),
                            delta=arguments,
                        )
                elif event_type == "response.output_item.done":
                    item = data.get("item") or {}
                    if item.get("type") == "function_call":
                        item_id = str(item.get("id") or "")
                        if item_id not in tool_indexes:
                            index = int(data.get("output_index", 0))
                            tool_indexes[item_id] = index
                            tool_ids[item_id] = str(item.get("call_id") or item_id)
                            tool_names[item_id] = str(item.get("name") or "")
                            yield StreamEvent(
                                type="toolcall_start", content_index=index,
                                tool_call_id=tool_ids[item_id], tool_name=tool_names[item_id],
                            )
                        arguments = item.get("arguments")
                        if isinstance(arguments, str):
                            yield StreamEvent(
                                type="toolcall_arguments",
                                content_index=tool_indexes[item_id],
                                tool_call_id=tool_ids[item_id], delta=arguments,
                            )
                elif event_type in {"response.failed", "error"}:
                    error = data.get("error") or (data.get("response") or {}).get("error") or {}
                    message = error.get("message") if isinstance(error, dict) else str(error)
                    raise RuntimeError(str(message or "OpenAI Responses stream failed"))
                elif event_type in {"response.completed", "response.incomplete"}:
                    # An incomplete response stopped early (for example at
                    # max_output_tokens) but still used and billed tokens.
                    result = data.get("response") or {}
                    output = result.get("output")
                    if (replay_scope and event_type == "response.completed" and isinstance(output, list)
                            and output and all(isinstance(item, dict) and item.get("type") in
                                               {"reasoning", "message", "function_call"} for item in output)):
                        yield StreamEvent(type="provider_state", provider_state={
                            "scope": replay_scope, "prefix": _input_digest(input_items), "items": output,
                        })
                    usage = result.get("usage") or {}
                    details = usage.get("output_tokens_details") or {}
                    input_details = usage.get("input_tokens_details") or {}
                    yield StreamEvent(
                        type="usage",
                        prompt_tokens=usage.get("input_tokens"),
                        cache_read_tokens=input_details.get("cached_tokens"),
                        cache_write_tokens=input_details.get("cache_write_tokens"),
                        completion_tokens=usage.get("output_tokens"),
                        reasoning_tokens=details.get("reasoning_tokens"),
                        total_tokens=usage.get("total_tokens"),
                    )
                    if event_type == "response.incomplete":
                        reason = (result.get("incomplete_details") or {}).get("reason")
                        yield StreamEvent(
                            type="incomplete",
                            incomplete_reason=str(reason) if reason else None,
                        )
        yield StreamEvent(type="done", content_index=0)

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

    @property
    def _headers(self) -> Dict[str, str]:
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Accept": "text/event-stream",
            "Content-Type": "application/json",
        }
        headers.update(self.extra_headers)
        headers.update(getattr(self, "_request_headers", {}))
        return headers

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
        """The effort to send, or None to leave it to the API.

        ``requested`` is a Symphony level (``off``, ``low`` ...) or the
        provider's own value (``none``). The catalog maps levels to values and
        marks the ones this model doesn't take; without catalog levels the
        request is sent as given.
        """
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
        items: List[Dict[str, Any]] = []
        result_ids = OpenAIProvider._tool_result_ids(messages)
        pending_images: List[Dict[str, Any]] = []

        def flush_images() -> None:
            if not pending_images:
                return
            items.append(
                {
                    "role": "user",
                    "content": to_openai_chat_content(list(pending_images)),
                }
            )
            pending_images.clear()

        for message in messages:
            if message.role == "tool":
                text, images = split_text_and_images(message.content)
                formatted: Dict[str, Any] = {"role": "tool", "content": text}
                if message.tool_call_id:
                    formatted["tool_call_id"] = message.tool_call_id
                items.append(formatted)
                pending_images.extend(images)
                continue
            flush_images()
            formatted = {
                "role": message.role,
                "content": to_openai_chat_content(message.content),
            }
            if message.tool_call_id:
                formatted["tool_call_id"] = message.tool_call_id
            if message.tool_calls:
                formatted["tool_calls"] = message.tool_calls
            items.append(formatted)
            items.extend(OpenAIProvider._missing_chat_tool_messages(result_ids, message))
        flush_images()
        return items

    @staticmethod
    def _responses_input(
        messages: List[Message],
        *,
        codex: bool = False,
        replay_scope: Optional[str] = None,
    ) -> tuple[List[Dict[str, Any]], str]:
        items: List[Dict[str, Any]] = []
        result_ids = OpenAIProvider._tool_result_ids(messages)
        pending_images: List[Dict[str, Any]] = []
        instructions_parts: List[str] = []
        prefix = hashlib.sha256()
        hashed_items = 0

        def prefix_digest() -> str:
            nonlocal hashed_items
            for item in items[hashed_items:]:
                _hash_input_item(prefix, item)
            hashed_items = len(items)
            return prefix.hexdigest()

        def content_for(body: Any, role: str) -> Any:
            return to_openai_responses_content(body, role=role, typed_parts=codex)

        def as_message(role: str, content: Any) -> Dict[str, Any]:
            item: Dict[str, Any] = {"role": role, "content": content}
            if codex:
                item["type"] = "message"
            return item

        def flush_images() -> None:
            if not pending_images:
                return
            items.append(as_message("user", content_for(list(pending_images), "user")))
            pending_images.clear()

        for message in messages:
            if codex and message.role == "system":
                text = text_from_content(message.content)
                if text:
                    instructions_parts.append(text)
                continue
            if message.role == "tool":
                text, images = split_text_and_images(message.content)
                items.append(
                    {
                        "type": "function_call_output",
                        "call_id": message.tool_call_id,
                        "output": text,
                    }
                )
                pending_images.extend(images)
                continue
            flush_images()
            state = message.provider_state or {}
            if (codex and replay_scope and message.role == "assistant"
                    and state.get("scope") == replay_scope
                    and state.get("assistant_signature") == message.assistant_signature()
                    and state.get("prefix") == prefix_digest()
                    and isinstance(state.get("items"), list)
                    and all(isinstance(item, dict) and item.get("type") in
                            {"reasoning", "message", "function_call"} for item in state["items"])):
                output = state["items"]
                # The harness must have seen the same function calls it intends
                # to execute. Never restore a call that wasn't recorded.
                recorded = [call.get("id") for call in message.tool_calls or []]
                returned = [item.get("call_id") for item in output if item.get("type") == "function_call"]
                if recorded == returned:
                    items.extend(output)
                    for call_id in recorded:
                        missing = OpenAIProvider._missing_responses_output(result_ids, call_id)
                        if missing is not None:
                            items.append(missing)
                    continue
            if message.content:
                content = content_for(message.content, message.role)
                if content:
                    items.append(as_message(message.role, content))
            for tool_call in message.tool_calls or []:
                function = tool_call.get("function") or {}
                items.append(
                    {
                        "type": "function_call",
                        "call_id": tool_call.get("id"),
                        "name": function.get("name"),
                        "arguments": function.get("arguments", "{}"),
                    }
                )
                missing = OpenAIProvider._missing_responses_output(result_ids, tool_call.get("id"))
                if missing is not None:
                    items.append(missing)
        flush_images()
        return items, "\n\n".join(instructions_parts)

    @staticmethod
    def _missing_chat_tool_messages(
        result_ids: set[str],
        message: Message,
    ) -> List[Dict[str, Any]]:
        missing: List[Dict[str, Any]] = []
        for tool_call in message.tool_calls or []:
            call_id = tool_call.get("id")
            if call_id is None or str(call_id) in result_ids:
                continue
            missing.append(
                {
                    "role": "tool",
                    "tool_call_id": str(call_id),
                    "content": _MISSING_TOOL_OUTPUT,
                }
            )
        return missing

    @staticmethod
    def _missing_responses_output(
        result_ids: set[str],
        call_id: Any,
    ) -> Optional[Dict[str, Any]]:
        if call_id is None or str(call_id) in result_ids:
            return None
        return {
            "type": "function_call_output",
            "call_id": str(call_id),
            "output": _MISSING_TOOL_OUTPUT,
        }

    @staticmethod
    def _tool_result_ids(messages: List[Message]) -> set[str]:
        return {
            str(message.tool_call_id)
            for message in messages
            if message.role == "tool" and message.tool_call_id is not None
        }


def _hash_input_item(digest: Any, item: Dict[str, Any]) -> None:
    digest.update(json.dumps(item, sort_keys=True, separators=(",", ":")).encode())
    digest.update(b"\n")


def _input_digest(items: List[Dict[str, Any]]) -> str:
    digest = hashlib.sha256()
    for item in items:
        _hash_input_item(digest, item)
    return digest.hexdigest()


def prompt_cache_key(
    model_name: str,
    messages: List[Message],
    tools: Optional[List[Dict[str, Any]]],
) -> str:
    """A key that stays the same while the model, system prompt and tools do.

    Every turn of a session sends the same prefix, so its requests share one
    key and land on the cache that already holds that prefix.
    """
    prefix = {
        "model": model_name,
        "system": [message.content for message in messages if message.role == "system"],
        "tools": tools or [],
    }
    digest = hashlib.sha256(
        json.dumps(prefix, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    return f"symphony-{digest[:32]}"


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
    if is_retryable_http_status(response.status_code):
        raise httpx.HTTPStatusError(
            detail,
            request=response.request,
            response=response,
        )
    raise RuntimeError(detail)
