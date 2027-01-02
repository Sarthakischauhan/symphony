from __future__ import annotations

import asyncio
import inspect
from contextvars import ContextVar
from typing import Annotated, Any, Callable, Dict, Optional, Union

from pydantic import BaseModel, Field, PydanticUserError, TypeAdapter, ValidationError, WithJsonSchema, create_model

current_tool_call_id: ContextVar[str] = ContextVar("tool_call_id", default="")
_UNTYPED = Annotated[Any, WithJsonSchema({"type": "string"})]


class Tool:
    def __init__(self, func: Optional[Callable[..., Any]] = None, *, name: Optional[str] = None,
                 description: Optional[str] = None, parameters: Optional[Dict[str, Any]] = None,
                 parallel: bool = False, timeout: Optional[float] = None,
                 enabled: Union[bool, Callable[[], bool]] = True,
                 on_error: Optional[Callable[[Exception], str]] = None,
                 requires_approval: Union[bool, Callable[[Dict[str, Any]], bool]] = False,
                 replay_safe: bool = False) -> None:
        self.func = func
        self.name = name or (func.__name__ if func else "")
        self.description = description or (inspect.getdoc(func) if func else None) or "No description provided."
        self.signature = _signature(func) if func else None
        self.parameters = parameters
        self._arguments = _arguments_model(self.signature) if self.signature and parameters is None else None
        self.parallel = parallel
        if timeout is not None and timeout <= 0:
            raise ValueError("timeout must be positive or None")
        self.timeout = timeout
        self.enabled = enabled
        self.on_error = on_error
        self.requires_approval = requires_approval
        self.replay_safe = replay_safe

    def needs_approval(self, arguments: Dict[str, Any]) -> bool:
        check = self.requires_approval
        return check(arguments) if callable(check) else check

    def is_enabled(self) -> bool:
        return self.enabled() if callable(self.enabled) else self.enabled

    def get_schema(self) -> Dict[str, Any]:
        return {"name": self.name, "description": self.description,
                "parameters": self.parameters if self.parameters is not None else self._infer_parameters()}

    def _infer_parameters(self) -> Dict[str, Any]:
        if self._arguments is None:
            return {"type": "object", "properties": {}, "required": []}
        schema = self._arguments.model_json_schema()
        schema.pop("title", None)
        for prop in schema.get("properties", {}).values():
            prop.pop("title", None)
        schema.setdefault("required", [])
        return schema

    def _validated(self, args: Dict[str, Any]) -> Dict[str, Any]:
        try:
            parsed = self._arguments.model_validate(args)
        except ValidationError as exc:
            problems = "; ".join(f"{'.'.join(map(str, error['loc']))}: {error['msg']}" for error in exc.errors())
            raise ValueError(f"Invalid arguments for {self.name}: {problems}") from None
        fields = self._arguments.model_fields
        return {fields[key].alias: value for key, value in parsed if key in parsed.model_fields_set}

    def call_metadata(self, call_id: str) -> Dict[str, Any]:
        del call_id
        return {}

    async def execute(self, *, sink: Any, args: Dict[str, Any]) -> Any:
        if self.func is None or self.signature is None:
            raise NotImplementedError(f"{type(self).__name__}.execute")
        params = self.signature.parameters
        if self._arguments is not None:
            args = {**args, **self._validated(args)}
        takes_any = any(param.kind == param.VAR_KEYWORD for param in params.values())
        kwargs = {key: value for key, value in args.items()
                  if takes_any or (key in params and params[key].kind != params[key].VAR_KEYWORD)}
        if "sink" in params:
            kwargs["sink"] = sink
        if self.timeout is not None and not inspect.iscoroutinefunction(self.func):
            return await asyncio.to_thread(self.func, **kwargs)
        result = self.func(**kwargs)
        return await result if inspect.isawaitable(result) else result


def _signature(func: Callable[..., Any]) -> inspect.Signature:
    try:
        return inspect.signature(func, eval_str=True)
    except (NameError, AttributeError, SyntaxError, TypeError):
        return inspect.signature(func)


def _arguments_model(signature: inspect.Signature) -> type[BaseModel]:
    fields: Dict[str, Any] = {}
    for index, (name, param) in enumerate(signature.parameters.items()):
        if name == "sink" or param.kind in (param.VAR_POSITIONAL, param.VAR_KEYWORD):
            continue
        default = ... if param.default is param.empty else param.default
        fields[f"field_{index}"] = (_annotation(param), Field(default, alias=name))
    return create_model("Arguments", **fields)


def _annotation(param: inspect.Parameter) -> Any:
    if param.annotation is param.empty:
        return _UNTYPED
    try:
        TypeAdapter(param.annotation).json_schema()
    except PydanticUserError:
        return _UNTYPED
    return param.annotation
