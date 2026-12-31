"""What a model turn costs at catalog prices.

``output_tokens`` is everything billed as output, thinking included, as provider adapters report it in ``completion_tokens``.
``reasoning_tokens`` is accepted for symphony-harness 0.0.19 and older, which pass it, and is never charged on top.
"""

from __future__ import annotations

from core_ai.models.registry import get_model
from core_ai.models.types import ModelPrice

__all__ = ["format_cost", "model_price", "turn_cost"]

MILLION = 1_000_000
HOUR_WRITE_RATE = 2.0


def model_price(model_id: str) -> ModelPrice | None:
    provider, _, name = model_id.partition(":")
    if not name:
        return None
    model = get_model(provider, name)
    return model.price if model is not None else None


def turn_cost(
    model_id: str,
    *,
    input_tokens: int,
    output_tokens: int,
    cache_read_tokens: int = 0,
    cache_write_tokens: int = 0,
    cache_write_1h_tokens: int = 0,
    reasoning_tokens: int = 0,
) -> float:
    price = model_price(model_id)
    if price is None:
        return 0.0
    cached = max(cache_read_tokens, 0)
    written = max(cache_write_tokens, 0)
    long_lived = min(max(cache_write_1h_tokens, 0), written)
    fresh = max(input_tokens - cached - written, 0)
    read_rate = price.input if price.cache_read is None else price.cache_read
    write_rate = price.input if price.cache_write is None else price.cache_write
    return (
        fresh * price.input
        + max(output_tokens, 0) * price.output
        + cached * read_rate
        + (written - long_lived) * write_rate
        + long_lived * price.input * HOUR_WRITE_RATE
    ) / MILLION


def format_cost(amount: float) -> str:
    if amount <= 0:
        return "$0.00"
    if amount >= 0.01:
        return f"${amount:,.2f}"
    return f"${amount:.4f}"
