from __future__ import annotations

from typing import Any, Mapping

from coding_agent.tools.browser import BrowserTool
from core_harness.events import TERMINAL_RUN_EVENTS
from core_harness.extensions import ExtensionAPI


def setup(api: ExtensionAPI) -> None:
    counts: dict[str, tuple[int, int]] = {}

    async def publish(topic: str, data: dict[str, Any]) -> None:
        run = data["run_id"]
        action, status = data["action"], data["status"]
        passed, diagnostics = counts.get(run, (0, 0))
        if action == "open" and status == "started":
            passed, diagnostics = 0, 0
        passed += int(action == "assert_text" and status == "completed")
        diagnostics = data.get("diagnostics", diagnostics)
        counts[run] = passed, diagnostics
        message = f"{action.replace('_', ' ')} · {status}"
        if action == "assert_text" and status == "completed":
            message = "Assertion passed"
        widget = {
            "title": "Browser", "message": message, "busy": status == "started",
            "warning": status in {"failed", "cancelled"},
            "notify": status == "completed" and action in {"open", "assert_text", "screenshot", "close", "diagnostics"},
            "detail": f"{passed} assertion{'s' if passed != 1 else ''} passed · {diagnostics} diagnostics",
            "clear_image": action in {"open", "screenshot"},
        }
        await api.emit(topic, {**data, "widget": widget})

    def finish(event: str, payload: Mapping[str, Any]) -> None:
        counts.pop(str(payload.get("run_id")), None)
        tool.on_run_finished(event, payload)

    tool = BrowserTool(publish)
    api.register_tool(tool)
    api.on("tool_execution_started", tool.on_call_started)
    api.on("tool_execution_completed", tool.on_call_completed)
    for event in sorted(TERMINAL_RUN_EVENTS):
        api.on(event, finish)
    api.on_close(tool.dispose)
