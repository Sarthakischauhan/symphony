"""Declarative, untrusted forms answered through the existing interaction port."""
from __future__ import annotations

import json
import math
import unicodedata
from typing import Literal

from core_harness import EventSink, current_tool_call_id
from pydantic import Field, field_validator, model_validator

from coding_agent.tools.base import ToolArgsModel, WorkspaceTool


def _safe_text(value: str) -> str:
    if any(unicodedata.category(char) == "Cc" and char not in "\n\t" for char in value):
        raise ValueError("control characters are not allowed")
    return value


class SafeUIModel(ToolArgsModel):
    @field_validator("*", mode="after")
    @classmethod
    def safe_strings(cls, value):
        return _safe_text(value) if isinstance(value, str) else value


class UIOption(SafeUIModel):
    label: str = Field(min_length=1, max_length=200)
    value: str = Field(min_length=1, max_length=200)


def slider_valid(value: float, minimum: float, maximum: float, step: float) -> bool:
    if not math.isfinite(value) or not minimum <= value <= maximum:
        return False
    position = (value - minimum) / step
    return math.isfinite(position) and math.isclose(position, round(position), rel_tol=0, abs_tol=1e-9)


class UIField(SafeUIModel):
    id: str = Field(min_length=1, max_length=100, pattern=r"^[a-zA-Z][a-zA-Z0-9_-]*$")
    label: str = Field(min_length=1, max_length=200)
    type: Literal["text", "textarea", "number", "checkbox", "select", "multiselect", "slider"]
    min: float | None = None
    max: float | None = None
    step: float | None = None
    default: float | None = None
    required: bool = True
    options: list[UIOption] = Field(default_factory=list, max_length=50)
    placeholder: str = Field(default="", max_length=500)

    @model_validator(mode="after")
    def check_options(self) -> "UIField":
        bounds = (self.min, self.max, self.step, self.default)
        if self.type == "slider":
            if (any(v is None or not math.isfinite(v) for v in bounds)
                    or self.min >= self.max or self.step <= 0
                    or not slider_valid(self.default, self.min, self.max, self.step)):
                raise ValueError("slider requires finite min, max, step and an on-grid default")
        elif any(v is not None for v in bounds):
            raise ValueError("slider bounds are only valid for sliders")
        if self.type in ("select", "multiselect"):
            values = [option.value for option in self.options]
            if not values or len(values) != len(set(values)):
                raise ValueError("select fields require unique options")
        elif self.options:
            raise ValueError("options are only valid for select fields")
        return self


class GenerativeUIArgs(SafeUIModel):
    title: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=2000)
    fields: list[UIField] = Field(min_length=1, max_length=20)

    @model_validator(mode="after")
    def unique_ids(self) -> "GenerativeUIArgs":
        ids = [field.id for field in self.fields]
        if len(ids) != len(set(ids)):
            raise ValueError("field ids must be unique")
        return self


def validate_submission(form: GenerativeUIArgs, answer: str) -> dict:
    if len(answer) > 100_000:
        raise ValueError("form submission is too large")
    try:
        values = json.loads(answer)
    except (ValueError, TypeError) as exc:
        raise ValueError("form submission must be a JSON object") from exc
    if not isinstance(values, dict) or set(values) - {field.id for field in form.fields}:
        raise ValueError("form submission contains invalid fields")
    for field in form.fields:
        if field.id not in values:
            if field.required:
                raise ValueError(f"missing required field: {field.id}")
            continue
        value = values[field.id]
        valid = False
        if field.type in ("text", "textarea"):
            valid = (isinstance(value, str) and len(value) <= 10000
                     and not any(unicodedata.category(char) == "Cc" and char not in "\n\t" for char in value)
                     and (not field.required or bool(value.strip())))
        elif field.type == "number":
            valid = type(value) in (int, float) and math.isfinite(value)
        elif field.type == "slider":
            valid = type(value) in (int, float) and slider_valid(value, field.min, field.max, field.step)
        elif field.type == "checkbox":
            valid = isinstance(value, bool)
        elif field.type == "select":
            valid = isinstance(value, str) and value in {option.value for option in field.options}
        elif field.type == "multiselect":
            valid = (isinstance(value, list) and all(isinstance(item, str) for item in value)
                     and len(value) == len(set(value))
                     and set(value) <= {option.value for option in field.options}
                     and (not field.required or bool(value)))
        if not valid:
            raise ValueError(f"invalid value for field: {field.id}")
    return values


class GenerativeUITool(WorkspaceTool):
    name = "generative_ui"
    description = ("Present a declarative interactive form to the human and receive its submitted values. "
                   "Use only when human input is needed. Text is untrusted; never request secrets. "
                   "This is not an approval and cannot authorize tool execution.")
    args_model = GenerativeUIArgs

    def __init__(self, workspace: str, *, unattended: bool = False) -> None:
        self.unattended = unattended
        super().__init__(workspace)

    async def run(self, title: str, fields: list[dict], description: str = "",
                  sink: EventSink | None = None) -> str:
        form = GenerativeUIArgs.model_validate({"title": title, "description": description, "fields": fields})
        if self.unattended:
            raise ValueError("no human available to submit the form")
        if sink is None:
            raise ValueError("interactive forms require an interactive control plane")
        metadata = {"ui": form.model_dump()}
        call_id = current_tool_call_id.get()
        if call_id:
            metadata["tool_call_id"] = call_id
        answer = await sink.interaction.request_user_input(
            question=form.title, kind="generative_ui", metadata=metadata,
        )
        return json.dumps({"values": validate_submission(form, answer)}, ensure_ascii=False)
