from __future__ import annotations

from coding_agent.tools.browser import BrowserTool
from core_harness.events import TERMINAL_RUN_EVENTS
from core_harness.extensions import ExtensionAPI

_tool: BrowserTool | None = None


def setup(api: ExtensionAPI) -> None:
    global _tool
    _tool = BrowserTool(api.emit)
    api.register_tool(_tool)
    api.on("tool_execution_started", _tool.on_call_started)
    api.on("tool_execution_completed", _tool.on_call_completed)
    for event in sorted(TERMINAL_RUN_EVENTS):
        api.on(event, _tool.on_run_finished)


def dispose() -> None:
    if _tool is not None:
        _tool.dispose()
