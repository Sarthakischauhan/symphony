"""Models a router lists (OpenRouter, Vercel AI Gateway), with the context window it reports.

OpenRouter's ``GET /models`` reports ``context_length`` and the AI Gateway's
reports ``context_window``, per model. The routed id names the model's
creator, ``creator/model``, so a model the listing gives no window for can
still take the window of the same model in the direct-provider catalog.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable

from core_ai.models import get_model

# The listing fields that carry a model's context window, per router.
CONTEXT_FIELDS = ("context_length", "context_window")


@dataclass(frozen=True)
class ListedModel:
    id: str
    context_limit: int | None = None


def with_context_limits(model_ids: Iterable[str], payload: object) -> list[ListedModel]:
    """Pair each id with the context window the same listing reports for it, if any."""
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
    """The catalog window of the model a routed id names, or None.

    ``creator/model`` splits at the first ``/``; the catalog entry is the one
    whose provider is ``creator`` and whose id is ``model``, both exactly.
    """
    creator, separator, model = routed_id.partition("/")
    if not separator or not creator or not model:
        return None
    upstream = get_model(creator, model)
    return upstream.context_limit if upstream is not None else None
