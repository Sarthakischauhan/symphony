from __future__ import annotations

import asyncio
from typing import Any, Dict, List

import pytest
from core_ai.types import Message

from core_harness import (
    DEFAULT_COMPACT_RATIO,
    ContextBudget,
    ContextGrowth,
    HarnessConfig,
    HarnessState,
    KeepSystemRecentCompactor,
)


def test_default_summary_ratio_stays_at_eighty_percent() -> None:
    assert DEFAULT_COMPACT_RATIO == 0.8
    assert HarnessConfig().context_budget().threshold(200_000) == 160_000


def test_ratio_none_never_compacts() -> None:
    assert ContextBudget(ratio=None).threshold(200_000) is None
    assert ContextBudget().threshold(None) is None


def test_ceiling_caps_large_windows() -> None:
    budget = ContextBudget(ratio=0.4, ceiling_tokens=150_000)
    assert budget.threshold(1_000_000) == 150_000
    assert budget.threshold(200_000) == 80_000


def test_reserve_and_growth_pull_threshold_below_hard_limit() -> None:
    budget = ContextBudget(ratio=0.95, reserve_tokens=16_000)
    assert budget.threshold(200_000) == 184_000
    assert budget.threshold(200_000, growth=30_000) == 154_000


def test_reserve_and_growth_never_take_more_than_a_quarter_each() -> None:
    budget = ContextBudget(ratio=1.0, reserve_tokens=1_000_000)
    assert budget.threshold(400, growth=1_000_000) == 200


def test_settled_context_raises_threshold_to_stop_thrashing() -> None:
    budget = ContextBudget(ratio=0.4)
    assert budget.threshold(200_000, settled=20_000) == 80_000
    assert budget.threshold(200_000, settled=70_000) == 110_000
    assert budget.threshold(200_000, settled=190_000) == 200_000


@pytest.mark.parametrize("kwargs", [{"ratio": 0}, {"ratio": 1.5}, {"ceiling_tokens": 0},
                                    {"reserve_tokens": -1}, {"growth_turns": -1}])
def test_budget_rejects_invalid_settings(kwargs: Dict[str, Any]) -> None:
    with pytest.raises(ValueError):
        ContextBudget(**kwargs)


def test_growth_tracks_peak_delta_over_window_and_resets() -> None:
    growth = ContextGrowth(turns=2)
    for tokens in (1_000, 5_000, 6_000, 6_500):
        growth.observe(tokens)
    assert growth.peak == 1_000
    growth.observe(4_000)
    growth.observe(10_000)
    assert growth.peak == 6_000
    growth.reset(3_000)
    assert growth.peak == 0
    assert ContextGrowth(turns=0).peak == 0


def test_config_builds_budget_from_fields() -> None:
    config = HarnessConfig(context_compact_ratio=0.5, context_compact_ceiling_tokens=90_000,
                           context_reserve_tokens=8_000, context_growth_turns=3)
    assert config.context_budget() == ContextBudget(ratio=0.5, ceiling_tokens=90_000, reserve_tokens=8_000,
                                                    growth_turns=3)


def test_state_compacts_early_when_turns_grow_fast() -> None:
    state = HarnessState(compactor=KeepSystemRecentCompactor(),
                         context_budget=ContextBudget(ratio=0.9, growth_turns=3))
    events: List[str] = []

    async def emit(name: str, payload: Dict[str, Any]) -> None:
        events.append(name)

    async def step(tokens: int) -> None:
        await state.maybe_compact([Message(role="user", content="x")], turn=1, context_limit=100_000,
                                  tokens_used=tokens, context_left=None, emit=emit)

    async def run() -> None:
        await step(10_000)
        await step(70_000)
        assert state.compact_threshold(100_000) == 75_000
        assert not events
        await step(76_000)

    asyncio.run(run())
    assert events == ["compaction_started", "compaction_completed"]
    assert state.context_growth.peak == 0
    assert state.settled_tokens > 0
