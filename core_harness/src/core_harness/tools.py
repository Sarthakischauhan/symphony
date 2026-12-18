from __future__ import annotations

import inspect
from contextvars import ContextVar
from typing import Any, Callable, Dict, List, Optional

current_tool_call_id: ContextVar[str] = ContextVar("tool_call_id", default="")
_JSON_TYPES = {str: "string", int: "integer", float: "number", bool: "boolean", dict: "object", list: "array"}


class Tool:
    def __init__(self, func: Optional[Callable[..., Any]] = None, *, name: Optional[str] = None,
                 description: Optional[str] = None, parameters: Optional[Dict[str, Any]] = None,
                 parallel: bool = False) -> None:
        self.func = func
        self.name = name or (func.__name__ if func else "")
        self.description = description or (inspect.getdoc(func) if func else None) or "No description provided."
        self.signature = inspect.signature(func) if func else None
        self.parameters = parameters
        self.parallel = parallel

    def get_schema(self) -> Dict[str, Any]:
        return {"name": self.name, "description": self.description,
                "parameters": self.parameters if self.parameters is not None else self._infer_parameters()}

    def _infer_parameters(self) -> Dict[str, Any]:
        properties: Dict[str, Any] = {}
        required: List[str] = []
        for name, param in (self.signature.parameters.items() if self.signature else ()):
            if name == "sink" or param.kind in (param.VAR_POSITIONAL, param.VAR_KEYWORD):
                continue
            annotation = str if param.annotation is param.empty else param.annotation
            properties[name] = {"type": _JSON_TYPES.get(annotation, "string"), "description": f"Parameter {name}"}
            if param.default is param.empty:
                required.append(name)
        return {"type": "object", "properties": properties, "required": required}

    async def execute(self, *, sink: Any, args: Dict[str, Any]) -> Any:
        if self.func is None or self.signature is None:
            raise NotImplementedError(f"{type(self).__name__}.execute")
        params = self.signature.parameters
        takes_any = any(param.kind == param.VAR_KEYWORD for param in params.values())
        kwargs = {key: value for key, value in args.items()
                  if takes_any or (key in params and params[key].kind != params[key].VAR_KEYWORD)}
        if "sink" in params:
            kwargs["sink"] = sink
        result = self.func(**kwargs)
        return await result if inspect.isawaitable(result) else result
