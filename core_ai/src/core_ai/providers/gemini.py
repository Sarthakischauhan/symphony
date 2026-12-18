import base64
import json
import uuid
from typing import Any, AsyncGenerator, Dict, List, Optional

import httpx

from core_ai.content import split_text_and_images, to_gemini_parts
from core_ai.models.registry import get_model
from core_ai.providers.base import BaseProvider
from core_ai.providers.connection_pool import provider_client
from core_ai.providers.http import iter_sse_json, stream_with_retries, raise_if_request_too_large
from core_ai.types import Message, StreamEvent



class GeminiProvider(BaseProvider):
    """Google Gemini generateContent streaming provider."""

    def __init__(
        self,
        api_key: str,
        base_url: str = "https://generativelanguage.googleapis.com/v1beta",
        transport: Optional[httpx.AsyncBaseTransport] = None,
    ):
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        # One client per provider, so back-to-back requests reuse a pooled
        # connection instead of a new TCP and TLS handshake each time.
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
    ) -> AsyncGenerator[StreamEvent, None]:
        del extra_headers
        async for event in stream_with_retries(
            lambda: self._stream_once(
                model_name,
                messages,
                tools,
                max_output_tokens=max_output_tokens,
                reasoning_effort=reasoning_effort,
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

    async def _stream_once(
        self,
        model_name: str,
        messages: List[Message],
        tools: Optional[List[Dict[str, Any]]] = None,
        max_output_tokens: Optional[int] = None,
        reasoning_effort: Optional[str] = None,
    ) -> AsyncGenerator[StreamEvent, None]:
        system, contents = self._contents_payload(messages)
        payload: Dict[str, Any] = {"contents": contents}
        if system:
            payload["systemInstruction"] = {"parts": [{"text": system}]}
        if tools:
            payload["tools"] = [
                {
                    "functionDeclarations": [
                        _gemini_tool_schema(tool)
                        for tool in tools
                    ]
                }
            ]
        generation: Dict[str, Any] = {}
        if max_output_tokens is not None:
            generation["maxOutputTokens"] = max_output_tokens
        thinking = _thinking_config(model_name, reasoning_effort)
        if thinking is not None:
            generation["thinkingConfig"] = thinking
        if generation:
            payload["generationConfig"] = generation

        model_id = model_name.removeprefix("models/")
        tool_index = 0
        call_ids: set[str] = set()
        latest_usage: Optional[StreamEvent] = None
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
                events, tool_index = self._translate(data, tool_index, call_ids)
                for event in events:
                    if event.type == "usage":
                        latest_usage = event
                        continue
                    yield event
        if latest_usage is not None:
            yield latest_usage
        yield StreamEvent(type="done", content_index=0)

    def _translate(
        self, data: Dict[str, Any], tool_index: int, call_ids: Optional[set[str]] = None
    ) -> tuple[List[StreamEvent], int]:
        call_ids = set() if call_ids is None else call_ids
        events: List[StreamEvent] = []
        prompt_feedback = data.get("promptFeedback") or {}
        if prompt_feedback.get("blockReason"):
            raise RuntimeError(
                str(prompt_feedback.get("blockReason") or "Gemini blocked the prompt")
            )
        for candidate in data.get("candidates") or []:
            content = candidate.get("content") or {}
            for part in content.get("parts") or []:
                if part.get("thought") and part.get("text"):
                    events.append(
                        StreamEvent(
                            type="reasoning_delta",
                            content_index=0,
                            delta=part["text"],
                        )
                    )
                    continue
                if part.get("text"):
                    events.append(
                        StreamEvent(
                            type="text_delta",
                            content_index=0,
                            delta=part["text"],
                        )
                    )
                    continue
                function_call = part.get("functionCall")
                if function_call:
                    signature = part.get("thoughtSignature")
                    call_id = _tool_call_id(function_call, call_ids)
                    events.append(
                        StreamEvent(
                            type="toolcall_start",
                            content_index=tool_index,
                            tool_call_id=call_id,
                            tool_name=function_call.get("name"),
                            tool_call_metadata={"thought_signature": signature}
                            if isinstance(signature, str) and signature
                            else None,
                        )
                    )
                    args = function_call.get("args")
                    if args:
                        events.append(
                            StreamEvent(
                                type="toolcall_delta",
                                content_index=tool_index,
                                delta=json.dumps(args, separators=(",", ":")),
                            )
                        )
                    tool_index += 1
        usage = data.get("usageMetadata") or {}
        if usage:
            events.append(
                StreamEvent(
                    type="usage",
                    prompt_tokens=usage.get("promptTokenCount"),
                    cache_read_tokens=usage.get("cachedContentTokenCount"),
                    completion_tokens=usage.get("candidatesTokenCount"),
                    reasoning_tokens=usage.get("thoughtsTokenCount"),
                    total_tokens=usage.get("totalTokenCount"),
                )
            )
        return events, tool_index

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

        def flush_tool_responses() -> None:
            if pending_responses:
                contents.append({"role": "user", "parts": list(pending_responses)})
                pending_responses.clear()

        for message in messages:
            if message.role == "system":
                flush_tool_responses()
                if isinstance(message.content, str) and message.content:
                    system_chunks.append(message.content)
                continue
            if message.role == "tool":
                name = call_names.get(str(message.tool_call_id or ""), "tool")
                text, images = split_text_and_images(message.content)
                pending_responses.append(
                    {
                        "functionResponse": {
                            "name": name,
                            "response": {"result": text},
                        }
                    }
                )
                pending_responses.extend(to_gemini_parts(images))
                continue
            flush_tool_responses()
            if message.role == "assistant":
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
                    metadata = (message.tool_call_metadata or {}).get(
                        str(call_id or ""), {}
                    )
                    signature = metadata.get("thought_signature")
                    if isinstance(signature, str) and signature:
                        function_call_part["thoughtSignature"] = signature
                    parts.append(function_call_part)
                if parts:
                    contents.append({"role": "model", "parts": parts})
                continue
            parts = to_gemini_parts(message.content)
            if parts:
                contents.append({"role": "user", "parts": parts})
        flush_tool_responses()
        return "\n\n".join(system_chunks), contents


def _tool_call_id(function_call: Dict[str, Any], used: set[str]) -> str:
    """Gemini's id when it sends a fresh one, otherwise a new unique id.

    Gemini often omits ``functionCall.id``. An id built from the call's position
    restarts every turn, so two calls in one session would share it and the
    second would overwrite the first wherever calls are keyed by id.
    """
    provided = function_call.get("id")
    call_id = provided if isinstance(provided, str) and provided and provided not in used else ""
    if not call_id:
        call_id = f"gemini-{uuid.uuid4().hex[:16]}"
    used.add(call_id)
    return call_id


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
    """Ask Gemini to think separately and return a summary, not answer text.

    Without ``includeThoughts``, a thinking model spends thought tokens and
    then writes that reasoning into the candidate text. The UI stores that
    text as the assistant message, so the transcript looks like the model
    never called a tool. ``thinkingLevel`` is only sent when this model
    advertises that effort.
    """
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
    """Convert the shared tool schema to Gemini's accepted JSON schema.

    Gemini rejects OpenAI-only fields and empty ``required`` arrays in some
    API versions.  Keep this adapter local to the Gemini provider so other
    providers continue receiving the canonical harness schema.
    """
    schema = tool.get("parameters") or {"type": "object", "properties": {}}
    defs = schema.get("$defs") if isinstance(schema, dict) else None
    defs = defs if isinstance(defs, dict) else {}

    def resolve(value: Any, seen: set[str]) -> Any:
        if isinstance(value, list):
            return [resolve(item, seen) for item in value]
        if not isinstance(value, dict):
            return value
        ref = value.get("$ref")
        if isinstance(ref, str) and ref.startswith("#/$defs/"):
            name = ref.removeprefix("#/$defs/")
            if name in seen or name not in defs:
                return {key: resolve(item, seen) for key, item in value.items() if key != "$ref"}
            merged = {**defs[name], **{key: item for key, item in value.items() if key != "$ref"}}
            return resolve(merged, seen | {name})
        result = {
            key: resolve(item, seen)
            for key, item in value.items()
            if key not in {"additionalProperties", "$schema", "strict", "$defs"}
        }
        if not result.get("required"):
            result.pop("required", None)
        return result

    def open_objects_as_strings(value: Any, *, root: bool = False) -> Any:
        # Gemini rejects an OBJECT with no properties ("should be non-empty for
        # OBJECT type"), so a free-form object argument goes out as a JSON
        # string. A tool that takes one must also accept the string form.
        if not isinstance(value, dict):
            return value
        if not root and value.get("type") == "object" and not value.get("properties"):
            description = str(value.get("description") or "").strip()
            return {"type": "string", "description": f"{description} A JSON object, encoded as a string.".strip()}
        converted = dict(value)
        if isinstance(value.get("properties"), dict):
            converted["properties"] = {
                name: open_objects_as_strings(item) for name, item in value["properties"].items()
            }
        if isinstance(value.get("items"), dict):
            converted["items"] = open_objects_as_strings(value["items"])
        if isinstance(value.get("anyOf"), list):
            converted["anyOf"] = [open_objects_as_strings(item) for item in value["anyOf"]]
        return converted

    return {
        "name": tool.get("name", ""),
        "description": tool.get("description", ""),
        "parameters": open_objects_as_strings(resolve(schema, set()), root=True),
    }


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
