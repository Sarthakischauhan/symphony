"""``generate_ui``: show the user an interface, drawn inline in the chat by the native client."""

from __future__ import annotations

import json
from typing import Any, Optional

from core_harness import ControlPlaneEventType, EventSink, current_tool_call_id
from pydantic import Field, model_validator

from coding_agent.addons.ui.catalog import UiCatalog, actions_in
from coding_agent.addons.ui.parts import describe_parts
from coding_agent.tools.base import ToolArgsModel, WorkspaceTool

UI_ID = r"^[a-zA-Z][a-zA-Z0-9_-]*$"


class GenerateUiFailed(RuntimeError):
    """The interface cannot be shown or answered; the message is what the model reads."""


class GenerateUiArgs(ToolArgsModel):
    title: str = Field(default="", max_length=200, description="Short title shown above the interface.")
    spec: Optional[dict[str, Any]] = Field(default=None, description=(
        'A json-render spec: {"root": key, "elements": {key: {"type", "props", "children", "on", "visible", '
        '"repeat"}}, "state": {...}}. A type is a part or a component.'
    ))
    id: Optional[str] = Field(default=None, min_length=1, max_length=60, pattern=UI_ID, description=(
        "Keep the interface live under this id: calling again with the same id redraws it in place "
        "(keeping what the user entered unless reset), and send actions reach you as messages."
    ))
    wait: bool = Field(default=False, description=(
        "Wait for the user: a Button whose press runs exit returns its result and the state to you. "
        "Leave false for something to look at or a live card."
    ))
    reset: bool = Field(default=False, description="With id: start again from spec.state instead of the user's values.")
    remove: bool = Field(default=False, description="With id: close that interface. No spec needed.")

    @model_validator(mode="after")
    def check(self) -> "GenerateUiArgs":
        if self.remove:
            if self.id is None:
                raise ValueError("remove needs the id of the interface to close")
            return self
        if self.spec is None:
            raise ValueError("spec is required unless remove is set")
        if not self.title:
            raise ValueError("title is required")
        return self


class GenerateUiTool(WorkspaceTool):
    name = "generate_ui"
    description = (
        "Draw an interface inline in the chat: a dashboard, a table, a chart, a form, a choice, or a live "
        "control panel. The spec is a json-render spec whose element types are parts or components. "
        "Every element is {type, props, children: [keys]}; put on/visible/repeat beside props. Bind inputs "
        'with {"$bindState": "/path"} and seed spec.state; show state with {"$state": "/path"} or '
        '{"$template": "${/path} items"}; compute with {"$calc": "${{replicas * 38}}/mo"} over top-level state '
        "keys (+ - * / % comparisons && || ?: and min max round fixed). Actions on an event (Button press): "
        "setState, pushState, removeState; exit {result} ends a waiting interface and returns result and state; send {name} "
        "(needs id) reaches you later as a user message \"[ui <id>] <name> {state}\". Color comes from the "
        "user's theme: use tone (primary, success, warn, danger, info, muted, heading, code, link), never hex. "
        "Keep it under about 30 rows. Use wait for forms and choices, id for something that stays live. "
        "Parts: " + describe_parts() + "."
    )
    args_model = GenerateUiArgs

    def __init__(self, workspace: str, *, unattended: bool = False, catalog: UiCatalog | None = None) -> None:
        self.unattended = unattended
        self.catalog = catalog or UiCatalog()
        super().__init__(workspace)

    def get_schema(self) -> dict[str, Any]:
        schema = super().get_schema()
        # Components can change on /reload, so the list is read each time the schema is.
        schema["description"] = f"{schema['description']} Components (expand to parts): {self.catalog.describe()}"
        return schema

    async def run(self, title: str = "", spec: dict[str, Any] | None = None, id: str | None = None,
                  wait: bool = False, reset: bool = False, remove: bool = False,
                  sink: EventSink | None = None) -> str:
        call_id = current_tool_call_id.get() or ""
        if remove:
            if sink is not None:
                await sink.emit(ControlPlaneEventType.UI_REMOVED, {"id": id, "tool_call_id": call_id})
            return f"Closed interface {id}."
        try:
            expanded = self.catalog.expand(spec or {})
        except ValueError as exc:
            raise GenerateUiFailed(str(exc)) from exc
        actions = actions_in(expanded)
        if "send" in actions and id is None:
            raise GenerateUiFailed("a send action needs an id, so its message can say which interface it came from")
        if wait and "exit" not in actions:
            raise GenerateUiFailed("wait needs a Button whose press runs the exit action, or the user cannot finish")
        if wait and self.unattended:
            raise GenerateUiFailed("no human is watching this run; nobody can use the interface, so continue without it")
        ui_id = id or f"call-{call_id}"
        if sink is not None:
            await sink.emit(ControlPlaneEventType.UI_SHOWN, {
                "id": ui_id, "title": title, "spec": expanded, "reset": reset, "wait": wait, "tool_call_id": call_id,
            })
        if not wait:
            if id is None:
                return f"Shown to the user: {title}"
            sends = f" Its send actions arrive as messages starting with [ui {id}]; do not wait for them." if "send" in actions else ""
            return f"Interface {id} is live: {title}.{sends}"
        if sink is None:
            raise GenerateUiFailed("a waiting interface needs an interactive control plane")
        metadata: dict[str, Any] = {"ui_id": ui_id, "ui_spec": expanded, "ui_title": title}
        if call_id:
            metadata["tool_call_id"] = call_id
        # Clients that cannot draw the interface ask this as a question; a typed answer comes back as text.
        answer = await sink.interaction.request_user_input(question=title, choices=[], metadata=metadata)
        answer = str(answer or "").strip()
        try:
            outcome = json.loads(answer)
        except ValueError:
            return json.dumps({"answer": answer}, ensure_ascii=False)
        return json.dumps(outcome if isinstance(outcome, dict) else {"answer": outcome}, ensure_ascii=False)


__all__ = ["GenerateUiArgs", "GenerateUiFailed", "GenerateUiTool"]
