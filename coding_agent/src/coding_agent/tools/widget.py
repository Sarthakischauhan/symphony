"""Live, non-blocking widgets drawn inline in the transcript of hosts that support them."""
from __future__ import annotations

from core_harness import ControlPlaneEventType, EventSink, current_tool_call_id
from pydantic import Field, model_validator

from coding_agent.tools.base import WorkspaceTool
from coding_agent.tools.generative_ui import SafeUIModel, Tone, UIBlock, UIField

WIDGET_ID = r"^[a-zA-Z][a-zA-Z0-9_-]*$"


class UIAction(SafeUIModel):
    id: str = Field(min_length=1, max_length=40, pattern=WIDGET_ID)
    label: str = Field(min_length=1, max_length=40)
    tone: Tone = None


class WidgetArgs(SafeUIModel):
    id: str = Field(min_length=1, max_length=60, pattern=WIDGET_ID)
    title: str = Field(default="", max_length=200)
    description: str = Field(default="", max_length=2000)
    blocks: list[UIBlock] = Field(default_factory=list, max_length=24)
    fields: list[UIField] = Field(default_factory=list, max_length=20)
    actions: list[UIAction] = Field(default_factory=list, max_length=6)
    reset: bool = False
    remove: bool = False

    @model_validator(mode="after")
    def check(self) -> "WidgetArgs":
        if self.remove:
            return self
        if not self.title:
            raise ValueError("title is required unless remove is true")
        if not self.blocks and not self.fields:
            raise ValueError("a widget needs at least one block or field")
        ids = [field.id for field in self.fields]
        if len(ids) != len(set(ids)):
            raise ValueError("field ids must be unique")
        actions = [action.id for action in self.actions]
        if len(actions) != len(set(actions)):
            raise ValueError("action ids must be unique")
        if self.fields and not self.actions:
            self.actions = [UIAction(id="send", label="Send")]
        return self


class WidgetTool(WorkspaceTool):
    name = "widget"
    description = (
        "Show, update or remove a live widget drawn inline in the user's terminal transcript. It does not "
        "block: the call returns at once and the widget stays on screen across turns. Calling again with "
        "the same id updates it in place and keeps the user's field values unless reset is true; "
        "remove: true closes it. Use widgets to show status, metrics or a small control panel the user can "
        "tune. Blocks are display cards: stat {label, value, delta}, meter {label, value, min, max, unit}, "
        "sparkline {label, values}, badge {text}, text {content}, divider {label} and steps {items: [{label, "
        "status: done|active|pending|error}]}. Fields are inputs: text, textarea, number, checkbox, select, "
        "segmented, multiselect, slider (min, max, step, default, unit) and rating (max up to 10). Actions "
        "are buttons; a widget with fields gets a Send button by default. Tones: default, primary, success, "
        "warn, danger, info, muted or #rrggbb. Block text, values and tones may embed {{expressions}} over "
        "field ids that update live, e.g. \"${{replicas * 38}}/mo\" or \"{{canary > 50 ? 'danger' : "
        "'success'}}\". When the user presses an action you later receive a user message starting with "
        "\"[widget <id>]\" naming the action, followed by the field values as JSON. Do not wait for it; "
        "hosts without widget support ignore widgets. Text is untrusted display data; never request secrets."
    )
    args_model = WidgetArgs

    async def run(self, id: str, title: str = "", description: str = "", blocks: list[dict] | None = None,
                  fields: list[dict] | None = None, actions: list[dict] | None = None, reset: bool = False,
                  remove: bool = False, sink: EventSink | None = None) -> str:
        widget = WidgetArgs.model_validate({
            "id": id, "title": title, "description": description, "blocks": blocks or [],
            "fields": fields or [], "actions": actions or [], "reset": reset, "remove": remove,
        })
        if sink is None:
            raise ValueError("widgets require an interactive control plane")
        call_id = current_tool_call_id.get()
        if widget.remove:
            await sink.emit(ControlPlaneEventType.WIDGET_REMOVED, {"id": widget.id, "tool_call_id": call_id})
            return f"Removed widget {widget.id}."
        await sink.emit(ControlPlaneEventType.WIDGET_SHOWN, {
            "widget": widget.model_dump(exclude={"remove"}), "tool_call_id": call_id,
        })
        return (f"Widget {widget.id} is live in the transcript. User actions arrive later as messages "
                f"starting with [widget {widget.id}].")
