from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable, Mapping

from core_ai.models import ModelPrice, get_model
from core_ai.models.types import ThinkingLevelMap

CONTEXT_FIELDS = ("context_length", "context_window")
_PER_TOKEN = 1_000_000
_THINKING_LEVELS = ("off", "minimal", "low", "medium", "high", "xhigh", "max")


@dataclass(frozen=True)
class ListedModel:
    id: str
    context_limit: int | None = None
    reasoning: bool = False
    thinking_level_map: ThinkingLevelMap = ()
    price: ModelPrice | None = None


def with_context_limits(model_ids: Iterable[str], payload: object) -> list[ListedModel]:
    listed = _listed_metadata(payload)
    empty = (None, False, (), None)
    return [
        ListedModel(model_id, *listed.get(model_id, empty))
        for model_id in model_ids
    ]


def upstream_context_limit(routed_id: str) -> int | None:
    creator, separator, model = routed_id.partition("/")
    if not separator or not creator or not model:
        return None
    upstream = get_model(creator, model)
    return upstream.context_limit if upstream is not None else None


def _listed_metadata(
    payload: object,
) -> dict[str, tuple[int | None, bool, ThinkingLevelMap, ModelPrice | None]]:
    listed: dict[str, tuple[int | None, bool, ThinkingLevelMap, ModelPrice | None]] = {}
    data = payload.get("data") if isinstance(payload, dict) else None
    for item in data if isinstance(data, list) else ():
        if not isinstance(item, dict):
            continue
        model_id = str(item.get("id") or "").strip()
        if not model_id or model_id in listed:
            continue
        listed[model_id] = (
            _context_limit(item),
            _reasoning(item),
            _thinking_levels(item.get("reasoning_options")),
            _listed_price(item.get("pricing")),
        )
    return listed


def _context_limit(item: Mapping[str, Any]) -> int | None:
    for field in CONTEXT_FIELDS:
        value = item.get(field)
        if isinstance(value, int) and not isinstance(value, bool) and value > 0:
            return value
    return None


def _reasoning(item: Mapping[str, Any]) -> bool:
    tags = item.get("tags")
    if isinstance(tags, list) and "reasoning" in tags:
        return True
    return _thinking_levels(item.get("reasoning_options")) != ()


def _thinking_levels(options: object) -> ThinkingLevelMap:
    values: set[str] = set()
    if isinstance(options, list):
        for option in options:
            if not isinstance(option, dict) or option.get("type") != "effort":
                continue
            raw = option.get("values")
            if isinstance(raw, list):
                values.update(value for value in raw if isinstance(value, str))
    if not values.intersection((*_THINKING_LEVELS, "none")):
        return ()
    return tuple(
        (
            level,
            "none" if level == "off" and "none" in values else level if level in values else None,
        )
        for level in _THINKING_LEVELS
    )


def _listed_price(pricing: object) -> ModelPrice | None:
    if not isinstance(pricing, dict):
        return None
    incoming = _per_million(pricing.get("input"))
    outgoing = _per_million(pricing.get("output"))
    if incoming is None or outgoing is None:
        return None
    return ModelPrice(
        incoming,
        outgoing,
        _per_million(pricing.get("input_cache_read")),
        _per_million(pricing.get("input_cache_write")),
    )


def _per_million(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        return None
    try:
        rate = float(value)
    except ValueError:
        return None
    if rate < 0 or rate >= 1e9:
        return None
    return rate * _PER_TOKEN


def openai_compatible_model_ids(payload: object) -> list[str]:
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, list):
        return []
    names: list[str] = []
    for item in data:
        if not isinstance(item, dict):
            continue
        model_id = str(item.get("id") or "").strip()
        if model_id and not is_embedding_model(model_id, item):
            names.append(model_id)
    return names


def is_embedding_model(name: str, item: Mapping[str, Any] | None = None) -> bool:
    haystacks = [name]
    if item:
        details = item.get("details") if isinstance(item.get("details"), dict) else {}
        haystacks.append(str(details.get("family") or ""))
        haystacks.append(str(item.get("owned_by") or ""))
    return any("embed" in value.lower() for value in haystacks if value)
