from __future__ import annotations

import math
from collections import deque
from dataclasses import dataclass
from typing import Deque, Optional

DEFAULT_COMPACT_RATIO = 0.8


@dataclass(frozen=True)
class ContextBudget:
    ratio: Optional[float] = DEFAULT_COMPACT_RATIO
    ceiling_tokens: Optional[int] = None
    reserve_tokens: int = 0
    growth_turns: int = 0

    def __post_init__(self) -> None:
        if self.ratio is not None and not 0 < self.ratio <= 1:
            raise ValueError("ratio must be in (0, 1] or None")
        if self.ceiling_tokens is not None and self.ceiling_tokens < 1:
            raise ValueError("ceiling_tokens must be positive or None")
        if self.reserve_tokens < 0 or self.growth_turns < 0:
            raise ValueError("reserve_tokens and growth_turns must be >= 0")

    def base(self, context_limit: int) -> int:
        assert self.ratio is not None
        base = math.ceil(context_limit * self.ratio)
        return min(base, self.ceiling_tokens) if self.ceiling_tokens is not None else base

    def hard_limit(self, context_limit: int, *, growth: int = 0) -> int:
        quarter = context_limit // 4
        return context_limit - min(self.reserve_tokens, quarter) - min(growth, quarter)

    def threshold(self, context_limit: Optional[int], *, growth: int = 0, settled: int = 0) -> Optional[int]:
        if self.ratio is None or context_limit is None:
            return None
        base = self.base(context_limit)
        wanted = max(base, settled + base // 2) if settled else base
        return max(min(wanted, self.hard_limit(context_limit, growth=growth)), 1)


class ContextGrowth:
    def __init__(self, turns: int) -> None:
        self.turns = turns
        self._deltas: Deque[int] = deque(maxlen=max(turns, 1))
        self._last: Optional[int] = None

    @property
    def peak(self) -> int:
        return max(self._deltas, default=0) if self.turns else 0

    def observe(self, tokens: int) -> None:
        if self._last is not None and tokens > self._last:
            self._deltas.append(tokens - self._last)
        self._last = tokens

    def reset(self, tokens: int) -> None:
        self._deltas.clear()
        self._last = tokens
