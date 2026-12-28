"""Structured output: a ``final_output`` tool whose arguments are the run's result."""

from __future__ import annotations

from typing import Any, Dict

from pydantic import TypeAdapter

from core_harness.tools import Tool

OUTPUT_TOOL_NAME = "final_output"
OUTPUT_REMINDER = f"Reply by calling the {OUTPUT_TOOL_NAME} tool with your answer."
MAX_OUTPUT_REMINDERS = 2
_WRAPPER = "result"


class OutputNotProduced(RuntimeError):
    """The model kept answering in text instead of calling ``final_output``."""


class OutputTool(Tool):
    def __init__(self, output_type: Any) -> None:
        self.adapter = TypeAdapter(output_type)
        schema = self.adapter.json_schema()
        self.wrapped = schema.get("type") != "object"
        if self.wrapped:
            definitions = schema.pop("$defs", None)
            schema = {"type": "object", "properties": {_WRAPPER: schema}, "required": [_WRAPPER],
                      **({"$defs": definitions} if definitions else {})}
        super().__init__(name=OUTPUT_TOOL_NAME, parameters=schema,
                         description="Give your final answer. Calling this ends the task.")
        self.clear()

    def clear(self) -> None:
        self.done = False
        self.value: Any = None

    def text(self) -> str:
        return self.adapter.dump_json(self.value).decode()

    async def execute(self, *, sink: Any, args: Dict[str, Any]) -> Any:
        del sink
        self.value = self.adapter.validate_python(args.get(_WRAPPER) if self.wrapped else args)
        self.done = True
        return "Recorded."
