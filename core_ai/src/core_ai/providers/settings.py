"""Translate ``ModelSettings`` into each provider's request shape."""

from __future__ import annotations

from typing import Any, Dict, Optional

from core_ai.types import ModelSettings

_CHOICES = ("auto", "required", "none")


def apply_chat(payload: Dict[str, Any], settings: Optional[ModelSettings]) -> Dict[str, Any]:
    if settings is None:
        return payload
    name = _named_tool(settings)
    choice = {"type": "function", "function": {"name": name}} if name else settings.tool_choice
    return _apply(payload, settings, choice)


def apply_responses(payload: Dict[str, Any], settings: Optional[ModelSettings]) -> Dict[str, Any]:
    if settings is None:
        return payload
    name = _named_tool(settings)
    choice = {"type": "function", "name": name} if name else settings.tool_choice
    return _apply(payload, settings, choice)


def apply_anthropic(payload: Dict[str, Any], settings: Optional[ModelSettings]) -> Dict[str, Any]:
    if settings is None:
        return payload
    if settings.cache_ttl:
        _set_cache_ttl(payload, settings.cache_ttl)
    name = _named_tool(settings)
    choice = None
    if name:
        choice = {"type": "tool", "name": name}
    elif settings.tool_choice:
        choice = {"type": "any" if settings.tool_choice == "required" else settings.tool_choice}
    return _apply(payload, settings, choice)


def apply_gemini(payload: Dict[str, Any], settings: Optional[ModelSettings]) -> Dict[str, Any]:
    if settings is None:
        return payload
    update: Dict[str, Any] = {}
    sampling = {"temperature": settings.temperature, "topP": settings.top_p}
    if generation := {key: value for key, value in sampling.items() if value is not None}:
        update["generationConfig"] = generation
    if settings.tool_choice:
        name = _named_tool(settings)
        mode = "ANY" if name else {"auto": "AUTO", "required": "ANY", "none": "NONE"}[settings.tool_choice]
        allowed = {"allowedFunctionNames": [name]} if name else {}
        update["toolConfig"] = {"functionCallingConfig": {"mode": mode, **allowed}}
    return _merge(_merge(payload, update), settings.extra_body)


def _apply(payload: Dict[str, Any], settings: ModelSettings, choice: Any) -> Dict[str, Any]:
    fields = {"temperature": settings.temperature, "top_p": settings.top_p,
              "tool_choice": choice if payload.get("tools") else None}
    update = {key: value for key, value in fields.items() if value is not None}
    return _merge(_merge(payload, update), settings.extra_body)


def _named_tool(settings: ModelSettings) -> Optional[str]:
    return None if settings.tool_choice in _CHOICES else settings.tool_choice


def _set_cache_ttl(payload: Dict[str, Any], ttl: str) -> None:
    last = (payload.get("messages") or [{}])[-1].get("content")
    tail = last if isinstance(last, list) else []
    for block in (payload, *(payload.get("system") or []), *(payload.get("tools") or []), *tail):
        if "cache_control" in block:
            block["cache_control"] = {**block["cache_control"], "ttl": ttl}


def _merge(base: Dict[str, Any], update: Dict[str, Any]) -> Dict[str, Any]:
    merged = dict(base)
    for key, value in update.items():
        old = merged.get(key)
        merged[key] = _merge(old, value) if isinstance(old, dict) and isinstance(value, dict) else value
    return merged
