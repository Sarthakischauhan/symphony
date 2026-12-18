from __future__ import annotations

from typing import Protocol

from browser_agent.page.decision import Decision
from browser_agent.page.models import Observation


class PageSession(Protocol):
    async def observe(self) -> Observation: ...

    async def act(self, decision: Decision) -> None: ...
