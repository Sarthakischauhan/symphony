from __future__ import annotations

import asyncio
from typing import Annotated, Literal, Optional

from pydantic import BaseModel, Field

from core_harness import Tool


class Point(BaseModel):
    x: int
    y: int


def _search(paths: list[str], mode: Literal["fast", "deep"], limit: Optional[int] = None,
            origin: Optional[Point] = None, note: Annotated[str, Field(description="Why")] = "",
            sink: object = None) -> str:
    return f"{paths} {mode} {limit} {origin!r}"


def _properties(tool: Tool) -> dict:
    return tool.get_schema()["parameters"]["properties"]


def test_schema_follows_postponed_annotations() -> None:
    schema = Tool(_search).get_schema()["parameters"]
    properties = schema["properties"]
    assert schema["required"] == ["paths", "mode"]
    assert properties["paths"] == {"items": {"type": "string"}, "type": "array"}
    assert properties["mode"] == {"enum": ["fast", "deep"], "type": "string"}
    assert {"type": "integer"} in properties["limit"]["anyOf"]
    assert properties["note"]["description"] == "Why"
    assert "Point" in schema["$defs"]
    assert "sink" not in properties


def test_execute_validates_and_converts_arguments() -> None:
    result = asyncio.run(Tool(_search).execute(
        sink=None, args={"paths": ["a"], "mode": "fast", "limit": "3", "origin": {"x": 1, "y": 2}, "extra": 1}))
    assert result == "['a'] fast 3 Point(x=1, y=2)"


def test_execute_reports_every_bad_argument() -> None:
    try:
        asyncio.run(Tool(_search).execute(sink=None, args={"paths": "a", "mode": "slow"}))
    except ValueError as exc:
        assert "paths:" in str(exc) and "mode:" in str(exc)
    else:
        raise AssertionError("expected ValueError")


def test_untyped_and_unsupported_annotations_stay_strings() -> None:
    def func(a, b: "Missing" = None):  # noqa: F821
        return a

    assert _properties(Tool(func))["a"] == {"type": "string"}
    assert _properties(Tool(func))["b"]["type"] == "string"


def test_parameter_names_may_shadow_model_attributes() -> None:
    def func(schema: str, model_config: int = 1, _hidden: str = ""):
        return schema

    assert list(_properties(Tool(func))) == ["schema", "model_config", "_hidden"]


def test_explicit_parameters_are_not_validated() -> None:
    def func(value: int):
        return value

    tool = Tool(func, parameters={"type": "object", "properties": {"value": {"type": "integer"}}})
    assert asyncio.run(tool.execute(sink=None, args={"value": "raw"})) == "raw"
