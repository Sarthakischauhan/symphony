"""Show the user a small terminal interface, drawn inline in the chat by the native client."""

from __future__ import annotations

import json
from typing import Any

from core_harness import EventSink, current_tool_call_id
from pydantic import Field, model_validator

from coding_agent.tools.base import ToolArgsModel, WorkspaceTool

# json-render's standard terminal components (@json-render/tui), which the client draws.
COMPONENTS = frozenset({
    "Stack", "Text", "Markdown", "Listbox", "Table", "Dialog", "Input", "Textarea", "CheckboxGroup", "Tabs",
    "ScrollArea", "Button", "Meter", "Sparkline", "Chart", "Canvas",
})
MAX_ELEMENTS = 200
MAX_SPEC_BYTES = 64_000


class ShowUiFailed(RuntimeError):
    """Nobody can answer the interface; the message is what the model reads."""


class ShowUiArgs(ToolArgsModel):
    title: str = Field(..., min_length=1, description="Short title shown above the interface.")
    spec: dict[str, Any] = Field(..., description=(
        'A json-render spec: {"root": key, "elements": {key: {"type", "props", "children"}}, "state": {...}}.'
    ))
    wait: bool = Field(default=False, description=(
        "Wait for the user to finish with the interface: a Button whose press runs the exit action "
        "returns its result and the interface's state to you. Leave false for something to look at."
    ))

    @model_validator(mode="after")
    def check_spec(self) -> "ShowUiArgs":
        problems = spec_problems(self.spec)
        if problems:
            raise ValueError("; ".join(problems[:5]))
        if self.wait and not has_exit(self.spec):
            raise ValueError("wait needs a Button whose press runs the exit action, or the user cannot finish")
        return self


def spec_problems(spec: dict[str, Any]) -> list[str]:
    """What keeps ``spec`` from drawing: a missing root, unknown components, children that do not exist."""
    if len(json.dumps(spec, ensure_ascii=False)) > MAX_SPEC_BYTES:
        return [f"spec is larger than {MAX_SPEC_BYTES} bytes"]
    root, elements = spec.get("root"), spec.get("elements")
    if not isinstance(elements, dict) or not elements:
        return ["spec.elements must be a non-empty object of elements by key"]
    if len(elements) > MAX_ELEMENTS:
        return [f"spec has more than {MAX_ELEMENTS} elements"]
    problems = [] if isinstance(root, str) and root in elements else [f"spec.root {root!r} is not an element key"]
    if "state" in spec and not isinstance(spec["state"], dict):
        problems.append("spec.state must be an object")
    for key, element in elements.items():
        if not isinstance(element, dict):
            problems.append(f"element {key!r} is not an object")
            continue
        kind = element.get("type")
        if kind not in COMPONENTS:
            problems.append(f"element {key!r} has unknown type {kind!r}; use one of {', '.join(sorted(COMPONENTS))}")
        children = element.get("children", [])
        if not isinstance(children, list) or any(child not in elements for child in children):
            problems.append(f"element {key!r} lists children that are not element keys")
    return problems


def has_exit(spec: dict[str, Any]) -> bool:
    """Whether some element runs the ``exit`` action, so a waiting interface can finish."""
    def bindings(value: Any) -> list[Any]:
        return value if isinstance(value, list) else [value]

    for element in spec.get("elements", {}).values():
        for binding in (element.get("on") or {}).values() if isinstance(element, dict) else ():
            if any(isinstance(item, dict) and item.get("action") == "exit" for item in bindings(binding)):
                return True
    return False


class ShowUiTool(WorkspaceTool):
    name = "show_ui"
    description = (
        "Draw a small terminal interface inline in the chat: a dashboard, a table to inspect, a chart, a form "
        "or a choice. The spec is a json-render spec of these components: Stack (layout: direction, gap, "
        "padding, border rounded|single|double|heavy, title), Text (content, tone, bold), Markdown (content), "
        "Table (columns [{label,width?,align?}], rows [{value,cells}]), Listbox and CheckboxGroup (items "
        "[{value,label}], value), Tabs (items, value; one child per tab), Input and Textarea (value, "
        "placeholder, label), Button (label, tone), Meter (value 0..1, label), Sparkline (values, label), "
        "Chart (series [{values, tone}]), ScrollArea (content or lines, mode plain|markdown|diff), Dialog, "
        "Canvas. Every element is {type, props, children: [keys]}; put on/visible/repeat beside props, not "
        "in them. Bind inputs with {\"$bindState\": \"/path\"} and seed spec.state. Actions: setState, "
        "pushState, removeState, and exit {result} which ends a waiting interface and returns its result "
        "and state to you. Color comes from the user's theme: use tone (primary, success, destructive, "
        "muted, heading, code, link, highlight), never hex colors. Keep it under about 30 rows. Use wait for "
        "forms and choices, not for something only to look at."
    )
    args_model = ShowUiArgs

    def __init__(self, workspace: str, *, unattended: bool = False) -> None:
        self.unattended = unattended
        super().__init__(workspace)

    async def run(self, title: str, spec: dict[str, Any], wait: bool = False, sink: EventSink | None = None) -> str:
        if not wait:
            return f"Shown to the user: {title}"
        if self.unattended:
            raise ShowUiFailed("no human is watching this run; nobody can use the interface, so continue without it")
        if sink is None:
            raise ShowUiFailed("a waiting interface needs an interactive control plane")
        call_id = current_tool_call_id.get()
        metadata: dict[str, Any] = {"ui_spec": spec, "ui_title": title}
        if call_id:
            metadata["tool_call_id"] = call_id
        # Clients that cannot draw the interface show this as a question; a typed answer comes back as text.
        answer = await sink.interaction.request_user_input(question=title, choices=[], metadata=metadata)
        answer = str(answer or "").strip()
        try:
            outcome = json.loads(answer)
        except ValueError:
            return json.dumps({"answer": answer}, ensure_ascii=False)
        return json.dumps(outcome if isinstance(outcome, dict) else {"answer": outcome}, ensure_ascii=False)
