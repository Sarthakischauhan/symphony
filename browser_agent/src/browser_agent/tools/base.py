from __future__ import annotations

from typing import Any, Optional

from browser_agent.page.decision import Decision
from browser_agent.page.protocol import PageSession
from browser_agent.page.render import render_page
from browser_agent.urls import require_http_url
from core_harness import Tool


def index_of(args: dict[str, Any]) -> Optional[int]:
    raw = args.get("index")
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return None
    return int(raw)


class PageTool(Tool):
    def __init__(self, session: PageSession, *, name: str, description: str, parameters: dict[str, Any]) -> None:
        super().__init__(name=name, description=description, parameters=parameters)
        self.session = session

    async def execute(self, *, sink: Any, args: dict[str, Any]) -> str:
        del sink
        try:
            require_http_url((await self.session.observe()).url)
            await self.session.act(self.decision(args))
            return render_page(await self.session.observe())
        except Exception as exc:
            return f"{type(exc).__name__}: {exc}"

    def decision(self, args: dict[str, Any]) -> Decision:
        raise NotImplementedError


__all__ = [
    "PageTool",
    "index_of",
]
