from __future__ import annotations

from browser_agent.page.protocol import PageSession
from browser_agent.page.snapshot import (
    _SNAPSHOT_JS,
    MAX_ELEMENTS,
    MAX_OPTIONS,
    MAX_PAGE_TEXT,
    observation_from_payload,
)
from browser_agent.playwright.browser import PlaywrightBrowser
from browser_agent.playwright.session import PlaywrightSession

__all__ = [
    "MAX_ELEMENTS",
    "MAX_OPTIONS",
    "MAX_PAGE_TEXT",
    "PageSession",
    "PlaywrightBrowser",
    "PlaywrightSession",
    "_SNAPSHOT_JS",
    "observation_from_payload",
]
