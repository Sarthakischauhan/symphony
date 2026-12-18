from __future__ import annotations

import asyncio
import json
import re
import sys
from dataclasses import asdict
from typing import Any

import httpx

from core_ai.models import ModelInfo, ModelPrice, register_model

_URL = "https://models.dev/api.json"
_PROVIDERS = {
    "openai": ("openai", "responses"),
    "google": ("gemini", "generate_content"),
    "anthropic": ("anthropic", "messages"),
    "xai": ("grok", "chat_completions"),
}
_LEVELS = ("off", "minimal", "low", "medium", "high", "xhigh", "max")
_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")


def parse_models(payload: object, providers: set[str]) -> tuple[ModelInfo, ...]:
    if not isinstance(payload, dict):
        raise ValueError("Invalid models.dev catalog")
    result: list[ModelInfo] = []
    for upstream, (provider, api) in _PROVIDERS.items():
        if provider not in providers:
            continue
        data = payload.get(upstream)
        models = data.get("models") if isinstance(data, dict) else None
        if not isinstance(models, dict):
            continue
        for model_id, metadata in models.items():
            info = _parse_model_entry(provider, api, model_id, metadata)
            if info is None:
                continue
            result.append(info)
            if len(result) >= 2000:
                return tuple(result)
    return tuple(result)


async def refresh_models(providers: tuple[str, ...]) -> int:
    supported = tuple(provider for provider in providers if provider in {item[0] for item in _PROVIDERS.values()})
    if not supported:
        return 0
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "core_ai.models.discovery",
        *supported,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        output, _ = await asyncio.wait_for(process.communicate(), timeout=20)
    except (asyncio.CancelledError, TimeoutError):
        if process.returncode is None:
            try:
                process.kill()
            except ProcessLookupError:
                pass
        await process.wait()
        raise
    if process.returncode:
        raise ValueError("models.dev refresh failed")
    records = json.loads(output)
    models = tuple(
        ModelInfo(
            **{
                **record,
                "price": ModelPrice(**record["price"]) if record["price"] else None,
                "thinking_level_map": tuple(tuple(level) for level in record["thinking_level_map"]),
            }
        )
        for record in records
    )
    if not models:
        raise ValueError("models.dev returned no compatible models")
    for model in models:
        register_model(model)
    return len(models)


def _parse_model_entry(provider: str, api: str, model_id: Any, metadata: Any) -> ModelInfo | None:
    if not isinstance(model_id, str) or not _ID.fullmatch(model_id) or not isinstance(metadata, dict):
        return None
    modalities = metadata.get("modalities")
    if not isinstance(modalities, dict) or not isinstance(modalities.get("output"), list):
        return None
    if metadata.get("tool_call") is not True or "text" not in modalities["output"]:
        return None
    if metadata.get("status") in ("deprecated", "retired", "disabled", "decommissioned"):
        return None
    limits = metadata.get("limit")
    context = limits.get("context") if isinstance(limits, dict) else None
    if not isinstance(context, int) or isinstance(context, bool) or context <= 0:
        context = None
    model_api = "chat_completions" if provider == "openai" and model_id.startswith(("o1", "o3", "o4")) else api
    return ModelInfo(
        id=model_id,
        provider=provider,
        api=model_api,
        reasoning=metadata.get("reasoning") is True,
        thinking_level_map=_parse_thinking_levels(metadata.get("reasoning_options")),
        context_limit=context,
        price=_parse_model_price(metadata.get("cost")),
    )


def _parse_thinking_levels(options: Any) -> tuple[tuple[str, str | None], ...]:
    values: set[str] = set()
    if isinstance(options, list):
        for option in options:
            if isinstance(option, dict) and option.get("type") == "effort" and isinstance(option.get("values"), list):
                values.update(v for v in option["values"] if isinstance(v, str))
    if not values.intersection((*_LEVELS, "none")):
        return ()
    return tuple(
        (level, "none" if level == "off" and "none" in values else level if level in values else None)
        for level in _LEVELS
    )


def _parse_model_price(cost: Any) -> ModelPrice | None:
    if not isinstance(cost, dict):
        return None
    incoming = _rate(cost, "input")
    outgoing = _rate(cost, "output")
    if incoming is None or outgoing is None:
        return None
    return ModelPrice(incoming, outgoing, _rate(cost, "cache_read"), _rate(cost, "cache_write"))


def _rate(cost: dict[str, Any], key: str) -> float | None:
    value = cost.get(key)
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) and 0 <= value < 1e9 else None


def _fetch_models(providers: set[str]) -> tuple[ModelInfo, ...]:
    with httpx.stream("GET", _URL, headers={"Accept": "application/json"}, timeout=8.0, follow_redirects=False) as response:
        response.raise_for_status()
        content = bytearray()
        for chunk in response.iter_bytes():
            content.extend(chunk)
            if len(content) > 16 * 1024 * 1024:
                raise ValueError("models.dev catalog exceeds size limit")
    return parse_models(json.loads(content), providers)


if __name__ == "__main__":
    try:
        print(json.dumps([asdict(model) for model in _fetch_models(set(sys.argv[1:]))]))
    except (ValueError, httpx.HTTPError, OSError):
        sys.exit(1)
