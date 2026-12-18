from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable, Mapping

from core_ai.models import get_model

CONTEXT_FIELDS = ("context_length", "context_window")


@dataclass(frozen=True)
class ListedModel:
    id: str
    context_limit: int | None = None


def with_context_limits(model_ids: Iterable[str], payload: object) -> list[ListedModel]:
    limits: dict[str, int] = {}
    data = payload.get("data") if isinstance(payload, dict) else None
    for item in data if isinstance(data, list) else ():
        if not isinstance(item, dict):
            continue
        model_id = str(item.get("id") or "").strip()
        for field in CONTEXT_FIELDS:
            value = item.get(field)
            if model_id and isinstance(value, int) and not isinstance(value, bool) and value > 0:
                limits[model_id] = value
                break
    return [ListedModel(model_id, limits.get(model_id)) for model_id in model_ids]


def upstream_context_limit(routed_id: str) -> int | None:
    creator, separator, model = routed_id.partition("/")
    if not separator or not creator or not model:
        return None
    upstream = get_model(creator, model)
    return upstream.context_limit if upstream is not None else None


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
