from __future__ import annotations

from typing import TYPE_CHECKING

from browser_agent.page.decision import Decision
from browser_agent.page.models import Observation
from browser_agent.page.snapshot import _SNAPSHOT_JS, MAX_ELEMENTS, MAX_OPTIONS, MAX_PAGE_TEXT, observation_from_payload

if TYPE_CHECKING:
    from playwright.async_api import Page


class PlaywrightSession:
    def __init__(self, page: Page) -> None:
        self.page = page

    async def observe(self) -> Observation:
        payload = await self.page.evaluate(_SNAPSHOT_JS, [MAX_ELEMENTS, MAX_OPTIONS, MAX_PAGE_TEXT])
        if not isinstance(payload, dict):
            raise RuntimeError("page snapshot was not an object")
        return observation_from_payload(payload)

    async def act(self, decision: Decision) -> None:
        target = self.page.locator(f'[data-browser-id="{decision.target_index()}"]')
        if decision.operation == "CLICK":
            await target.click(timeout=5000)
        elif decision.operation == "TYPE_TEXT":
            await target.fill(decision.type_value)
        elif decision.operation == "PRESS_ENTER":
            await target.press("Enter")
        elif decision.operation == "SELECT":
            await target.select_option(label=decision.select_option)
        elif decision.operation in {"SCROLL_DOWN", "SCROLL_UP"}:
            await self.page.mouse.wheel(0, 700 if decision.operation == "SCROLL_DOWN" else -700)
        elif decision.operation == "WAIT":
            await self.page.wait_for_timeout(300)
        await self.page.wait_for_timeout(50)
