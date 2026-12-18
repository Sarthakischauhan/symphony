from __future__ import annotations

from typing import TYPE_CHECKING, Optional

from browser_agent.playwright.session import PlaywrightSession
from browser_agent.urls import require_http_url

if TYPE_CHECKING:
    from playwright.async_api import Browser, Playwright


class PlaywrightBrowser:
    def __init__(self) -> None:
        self._playwright: Optional[Playwright] = None
        self._browser: Optional[Browser] = None

    async def start(self, *, headless: bool = True, sandbox: bool = True) -> None:
        from playwright.async_api import async_playwright

        self._playwright = await async_playwright().start()
        self._browser = await self._playwright.chromium.launch(
            headless=headless,
            chromium_sandbox=sandbox,
            args=[] if sandbox else ["--disable-dev-shm-usage"],
        )

    async def open(self, url: str) -> PlaywrightSession:
        require_http_url(url)
        if self._browser is None:
            raise RuntimeError("browser is not started")
        page = await self._browser.new_page(viewport={"width": 1100, "height": 800})
        await page.goto(url, wait_until="domcontentloaded", timeout=20000)
        return PlaywrightSession(page)

    async def stop(self) -> None:
        if self._browser is not None:
            await self._browser.close()
            self._browser = None
        if self._playwright is not None:
            await self._playwright.stop()
            self._playwright = None
