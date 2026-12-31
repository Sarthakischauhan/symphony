from __future__ import annotations

import base64
import json
import uuid
from typing import Any, AsyncGenerator, Dict, List, Optional

import httpx

from core_ai.content import split_text_and_images, to_gemini_parts
from core_ai.models.registry import get_model
from core_ai.providers.base import BaseProvider
from core_ai.providers.connection_pool import provider_client
from core_ai.providers.http import (
    iter_sse_json,
    raise_if_request_too_large,
    stream_with_retries,
)
from core_ai.providers.settings import apply_gemini
from core_ai.types import Message, ModelSettings, StreamEvent


class GeminiProvider(BaseProvider):
    def __init__(
        self,
        api_key: str,
        base_url: str = "https://generativelanguage.googleapis.com/v1beta",
        transport: Optional[httpx.AsyncBaseTransport] = None,
    ):
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self._client = provider_client(transport)

    async def aclose(self) -> None:
        await self._client.aclose()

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
        del extra_headers
        async for event in stream_with_retries(
            lambda: self._stream_once(
                model_name,
                messages,
                tools,
                max_output_tokens=max_output_tokens,
                reasoning_effort=reasoning_effort,
                settings=settings,
            )
        ):
            yield event

    async def generate_image(
        self,
        model_name: str,
        prompt: str,
        output_format: str = "png",
    ) -> tuple[bytes, str]:
        del output_format
        model_id = model_name.removeprefix("models/")
        payload = {
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {"responseModalities": ["TEXT", "IMAGE"]},
        }
        response = await self._client.post(
            f"{self.base_url}/models/{model_id}:generateContent",
            headers={
                "x-goog-api-key": self.api_key,
                "Content-Type": "application/json",
            },
            json=payload,
            timeout=120.0,
        )
        if response.status_code >= 400:
            raise_if_request_too_large(response)
            raise RuntimeError(_http_error(response))
        body = response.json()
        return _first_inline_image(body)

    def _build_stream_payload(
        self,
        model_name: str,
        messages: List[Message],
        tools: Optional[List[Dict[str, Any]]] = None,
        max_output_tokens: Optional[int] = None,
        reasoning_effort: Optional[str] = None,
        settings: Optional[ModelSettings] = None,
    ) -> Dict[str, Any]:
        system, contents = self._contents_payload(messages)
        payload: Dict[str, Any] = {"contents": contents}
        if system:
            payload["systemInstruction"] = {"parts": [{"text": system}]}
        if tools:
            payload["tools"] = [
                {"functionDeclarations": [_gemini_tool_schema(tool) for tool in tools]}
            ]
        generation: Dict[str, Any] = {}
        if max_output_tokens is not None:
            generation["maxOutputTokens"] = max_output_tokens
        thinking = _thinking_config(model_name, reasoning_effort)
        if thinking is not None:
            generation["thinkingConfig"] = thinking
        if generation:
            payload["generationConfig"] = generation
        return apply_gemini(payload, settings)

    async def _stream_once(
        self,
        model_name: str,
        messages: List[Message],
        tools: Optional[List[Dict[str, Any]]] = None,
        max_output_tokens: Optional[int] = None,
        reasoning_effort: Optional[str] = None,
        settings: Optional[ModelSettings] = None,
    ) -> AsyncGenerator[StreamEvent, None]:
        payload = self._build_stream_payload(
            model_name,
            messages,
            tools,
            max_output_tokens=max_output_tokens,
            reasoning_effort=reasoning_effort,
            settings=settings,
        )
        model_id = model_name.removeprefix("models/")
        parser = _GeminiStreamParser()
        async with self._client.stream(
            "POST",
            f"{self.base_url}/models/{model_id}:streamGenerateContent",
            params={"alt": "sse"},
            json=payload,
            headers=self._headers,
            timeout=60.0,
        ) as response:
            if response.status_code >= 400:
                raise_if_request_too_large(response)
                await response.aread()
                raise httpx.HTTPStatusError(
                    _http_error(response),
                    request=response.request,
                    response=response,
                )
            async for data in iter_sse_json(response):
                for event in parser.feed(data):
                    yield event
        for event in parser.finish():
            yield event

    @property
    def _headers(self) -> Dict[str, str]:
        return {
            "x-goog-api-key": self.api_key,
            "Accept": "text/event-stream",
            "Content-Type": "application/json",
        }

    @staticmethod
    def _contents_payload(messages: List[Message]) -> tuple[str, List[Dict[str, Any]]]:
        system_chunks: List[str] = []
        contents: List[Dict[str, Any]] = []
        pending_responses: List[Dict[str, Any]] = []
        call_names: Dict[str, str] = {}

        for message in messages:
            if message.role == "system":
                _flush_tool_responses(contents, pending_responses)
                if isinstance(message.content, str) and message.content:
                    system_chunks.append(message.content)
                continue
            if message.role == "tool":
                name = call_names.get(str(message.tool_call_id or ""), "tool")
                text, images = split_text_and_images(message.content)
                pending_responses.append(
                    {"functionResponse": {"name": name, "response": {"result": text}}}
                )
                pending_responses.extend(to_gemini_parts(images))
                continue
            _flush_tool_responses(contents, pending_responses)
            if message.role == "assistant":
                parts = _assistant_parts(message, call_names)
                if parts:
                    contents.append({"role": "model", "parts": parts})
                continue
            parts = to_gemini_parts(message.content)
            if parts:
                contents.append({"role": "user", "parts": parts})
        _flush_tool_responses(contents, pending_responses)
        return "\n\n".join(system_chunks), contents


_INCOMPLETE_REASONS = {
    "MAX_TOKENS": "max_output_tokens",
    **dict.fromkeys(("SAFETY", "RECITATION", "BLOCKLIST", "PROHIBITED_CONTENT", "SPII"), "content_filter"),
}


class _GeminiStreamParser:
    def __init__(self) -> None:
        self._tool_index = 0
        self._call_ids: set[str] = set()
        self._latest_usage: Optional[StreamEvent] = None
        self._ended = False

    def feed(self, data: Dict[str, Any]) -> List[StreamEvent]:
        prompt_feedback = data.get("promptFeedback") or {}
        if prompt_feedback.get("blockReason"):
            raise RuntimeError(
                str(prompt_feedback.get("blockReason") or "Gemini blocked the prompt")
            )
        events: List[StreamEvent] = []
        for candidate in data.get("candidates") or []:
            content = candidate.get("content") or {}
            for part in content.get("parts") or []:
                events.extend(self._part_events(part))
            self._ended = self._ended or bool(candidate.get("finishReason"))
            incomplete = _INCOMPLETE_REASONS.get(str(candidate.get("finishReason")))
            if incomplete:
                events.append(StreamEvent(type="incomplete", incomplete_reason=incomplete))
        usage = data.get("usageMetadata") or {}
        if usage:
            self._latest_usage = self._usage_event(usage)
        return events

    def finish(self) -> List[StreamEvent]:
        events: List[StreamEvent] = []
        if self._latest_usage is not None:
            events.append(self._latest_usage)
        if self._ended:
            events.append(StreamEvent(type="done", content_index=0))
        return events

    def _part_events(self, part: Dict[str, Any]) -> List[StreamEvent]:
        if part.get("thought") and part.get("text"):
            return [StreamEvent(type="reasoning_delta", content_index=0, delta=part["text"])]
        if part.get("text"):
            return [StreamEvent(type="text_delta", content_index=0, delta=part["text"])]
        function_call = part.get("functionCall")
        if not function_call:
            return []
        return self._function_call_events(part, function_call)

    def _function_call_events(
        self,
        part: Dict[str, Any],
        function_call: Dict[str, Any],
    ) -> List[StreamEvent]:
        tool_index = self._tool_index
        self._tool_index += 1
        signature = part.get("thoughtSignature")
        call_id = self._next_call_id(function_call)
        events = [
            StreamEvent(
                type="toolcall_start",
                content_index=tool_index,
                tool_call_id=call_id,
                tool_name=function_call.get("name"),
                tool_call_metadata={"thought_signature": signature}
                if isinstance(signature, str) and signature
                else None,
            )
        ]
        args = function_call.get("args")
        if args:
            events.append(
                StreamEvent(
                    type="toolcall_delta",
                    content_index=tool_index,
                    delta=json.dumps(args, separators=(",", ":")),
                )
            )
        return events

    def _next_call_id(self, function_call: Dict[str, Any]) -> str:
        provided = function_call.get("id")
        call_id = (
            provided
            if isinstance(provided, str) and provided and provided not in self._call_ids
            else ""
        )
        if not call_id:
            call_id = f"gemini-{uuid.uuid4().hex[:16]}"
        self._call_ids.add(call_id)
        return call_id

    @staticmethod
    def _usage_event(usage: Dict[str, Any]) -> StreamEvent:
        answer, thoughts = usage.get("candidatesTokenCount"), usage.get("thoughtsTokenCount")
        return StreamEvent(
            type="usage",
            prompt_tokens=usage.get("promptTokenCount"),
            cache_read_tokens=usage.get("cachedContentTokenCount"),
            completion_tokens=None if answer is None and thoughts is None else (answer or 0) + (thoughts or 0),
            reasoning_tokens=thoughts,
            total_tokens=usage.get("totalTokenCount"),
        )


def _flush_tool_responses(
    contents: List[Dict[str, Any]],
    pending_responses: List[Dict[str, Any]],
) -> None:
    if pending_responses:
        contents.append({"role": "user", "parts": list(pending_responses)})
        pending_responses.clear()


def _assistant_parts(message: Message, call_names: Dict[str, str]) -> List[Dict[str, Any]]:
    parts: List[Dict[str, Any]] = to_gemini_parts(message.content)
    for tool_call in message.tool_calls or []:
        function = tool_call.get("function") or {}
        raw_args = function.get("arguments") or "{}"
        try:
            parsed = json.loads(raw_args) if isinstance(raw_args, str) else raw_args
        except json.JSONDecodeError:
            parsed = {}
        name = function.get("name")
        call_id = tool_call.get("id")
        if call_id and name:
            call_names[str(call_id)] = str(name)
        function_call_part: Dict[str, Any] = {
            "functionCall": {
                "name": name,
                "args": parsed if isinstance(parsed, dict) else {},
            }
        }
        metadata = (message.tool_call_metadata or {}).get(str(call_id or ""), {})
        signature = metadata.get("thought_signature")
        if isinstance(signature, str) and signature:
            function_call_part["thoughtSignature"] = signature
        parts.append(function_call_part)
    return parts


def _first_inline_image(payload: Dict[str, Any]) -> tuple[bytes, str]:
    for candidate in payload.get("candidates") or []:
        content = candidate.get("content") or {}
        for part in content.get("parts") or []:
            inline = part.get("inlineData") or part.get("inline_data") or {}
            data = inline.get("data")
            if not data:
                continue
            media_type = str(
                inline.get("mimeType") or inline.get("mime_type") or "image/png"
            )
            return base64.b64decode(data), media_type
    raise RuntimeError("provider returned no image data")


def _thinking_config(
    model_name: str, reasoning_effort: Optional[str]
) -> Optional[Dict[str, Any]]:
    model_id = model_name.removeprefix("models/")
    model = get_model("gemini", model_id)
    if model is None or not model.reasoning:
        return None
    config: Dict[str, Any] = {"includeThoughts": True}
    level = _thinking_level(model.thinking_level_map, reasoning_effort)
    if level is not None:
        config["thinkingLevel"] = level
    return config


def _thinking_level(
    mapping: tuple[tuple[str, Optional[str]], ...], effort: Optional[str]
) -> Optional[str]:
    if not effort:
        return None
    for name, provider_value in mapping:
        if name == effort:
            return provider_value
    return None


def _gemini_tool_schema(tool: Dict[str, Any]) -> Dict[str, Any]:
    schema = tool.get("parameters") or {"type": "object", "properties": {}}
    defs = schema.get("$defs") if isinstance(schema, dict) else None
    defs = defs if isinstance(defs, dict) else {}
    return {
        "name": tool.get("name", ""),
        "description": tool.get("description", ""),
        "parameters": _open_objects_as_strings(
            _resolve_gemini_schema(schema, defs, set()), root=True
        ),
    }


def _resolve_gemini_schema(value: Any, defs: Dict[str, Any], seen: set[str]) -> Any:
    if isinstance(value, list):
        return [_resolve_gemini_schema(item, defs, seen) for item in value]
    if not isinstance(value, dict):
        return value
    ref = value.get("$ref")
    if isinstance(ref, str) and ref.startswith("#/$defs/"):
        name = ref.removeprefix("#/$defs/")
        if name in seen or name not in defs:
            return {
                key: _resolve_gemini_schema(item, defs, seen)
                for key, item in value.items()
                if key != "$ref"
            }
        merged = {
            **defs[name],
            **{key: item for key, item in value.items() if key != "$ref"},
        }
        return _resolve_gemini_schema(merged, defs, seen | {name})
    result = {
        key: _resolve_gemini_schema(item, defs, seen)
        for key, item in value.items()
        if key not in {"additionalProperties", "$schema", "strict", "$defs"}
    }
    if not result.get("required"):
        result.pop("required", None)
    return result


def _open_objects_as_strings(value: Any, *, root: bool = False) -> Any:
    if not isinstance(value, dict):
        return value
    if not root and value.get("type") == "object" and not value.get("properties"):
        description = str(value.get("description") or "").strip()
        return {
            "type": "string",
            "description": f"{description} A JSON object, encoded as a string.".strip(),
        }
    converted = dict(value)
    if isinstance(value.get("properties"), dict):
        converted["properties"] = {
            name: _open_objects_as_strings(item)
            for name, item in value["properties"].items()
        }
    if isinstance(value.get("items"), dict):
        converted["items"] = _open_objects_as_strings(value["items"])
    if isinstance(value.get("anyOf"), list):
        converted["anyOf"] = [_open_objects_as_strings(item) for item in value["anyOf"]]
    return converted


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
    return (response.text or "").strip() or f"HTTP {response.status_code}"
