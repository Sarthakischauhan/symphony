"""Named components: json-render templates made of parts, expanded on the server.

A component's ``spec`` is a json-render spec fragment (``root`` and ``elements``).
Inside it, ``{"$prop": "name"}`` (optionally with ``"default"``) is replaced by the
instance's prop of that name, anywhere in props, actions or visibility. The element
marked ``"slot": true`` receives the instance's own children. The instance's ``on``,
``visible`` and ``repeat`` move to the template's root element.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class UiComponent:
    name: str
    description: str
    spec: dict[str, Any]
    props: dict[str, str] = field(default_factory=dict)
    source: str = "builtin"

    def describe(self) -> str:
        props = ", ".join(f"{name} ({text})" if text else name for name, text in self.props.items())
        return f"{self.name}: {self.description}" + (f" Props: {props}." if props else "")


def _exit(result: Any) -> dict[str, Any]:
    return {"press": {"action": "exit", "params": {"result": result}}}


BUILTIN_COMPONENTS: tuple[UiComponent, ...] = (
    UiComponent(
        name="Panel",
        description="A rounded, titled box around its children.",
        props={"title": "", "tone": "border tone"},
        spec={"root": "box", "elements": {
            "box": {"type": "Stack", "slot": True, "props": {
                "border": "rounded", "padding": 1, "gap": 1,
                "title": {"$prop": "title", "default": ""}, "tone": {"$prop": "tone", "default": "muted"},
            }},
        }},
    ),
    UiComponent(
        name="Confirm",
        description="A yes or no question; with wait, returns result confirm or cancel.",
        props={"question": "", "confirm": "yes label", "cancel": "no label", "tone": "tone of the yes button"},
        spec={"root": "box", "elements": {
            "box": {"type": "Stack", "props": {"gap": 1}, "children": ["question", "buttons"]},
            "question": {"type": "Text", "props": {"content": {"$prop": "question"}}},
            "buttons": {"type": "Stack", "props": {"direction": "horizontal", "gap": 2}, "children": ["yes", "no"]},
            "yes": {"type": "Button", "props": {
                "label": {"$prop": "confirm", "default": "Confirm"}, "tone": {"$prop": "tone", "default": "primary"},
            }, "on": _exit("confirm")},
            "no": {"type": "Button", "props": {"label": {"$prop": "cancel", "default": "Cancel"}}, "on": _exit("cancel")},
        }},
    ),
    UiComponent(
        name="Choice",
        description="Pick one item; with wait, returns the chosen value as result.",
        props={"label": "", "items": "[{value,label}]", "path": "state path, default /choice", "submit": "button label"},
        spec={"root": "box", "elements": {
            "box": {"type": "Stack", "props": {"gap": 1}, "children": ["list", "go"]},
            "list": {"type": "Listbox", "props": {
                "label": {"$prop": "label", "default": ""}, "items": {"$prop": "items"},
                "value": {"$bindState": {"$prop": "path", "default": "/choice"}},
            }},
            "go": {"type": "Button", "props": {"label": {"$prop": "submit", "default": "Choose"}, "tone": "primary"},
                   "on": _exit({"$state": {"$prop": "path", "default": "/choice"}})},
        }},
    ),
    UiComponent(
        name="Metric",
        description="A big number with its trend underneath.",
        props={"label": "", "value": "", "delta": "", "values": "numbers for the trend", "tone": ""},
        spec={"root": "box", "elements": {
            "box": {"type": "Stack", "children": ["stat", "trend"]},
            "stat": {"type": "Stat", "props": {
                "label": {"$prop": "label", "default": ""}, "value": {"$prop": "value", "default": ""},
                "delta": {"$prop": "delta", "default": ""}, "tone": {"$prop": "tone", "default": "primary"},
            }},
            "trend": {"type": "Sparkline", "props": {
                "values": {"$prop": "values", "default": []}, "tone": {"$prop": "tone", "default": "primary"},
            }},
        }},
    ),
)


class _Missing:
    pass


MISSING = _Missing()


def substitute(value: Any, props: dict[str, Any]) -> Any:
    """``value`` with each ``{"$prop": name}`` replaced by ``props[name]`` (or its default; dropped if neither)."""
    if isinstance(value, dict):
        if "$prop" in value and set(value) <= {"$prop", "default"}:
            name = value["$prop"]
            if isinstance(name, str) and name in props:
                return props[name]
            return substitute(value["default"], props) if "default" in value else MISSING
        out = {}
        for key, item in value.items():
            resolved = substitute(item, props)
            if resolved is not MISSING:
                out[key] = resolved
        return out
    if isinstance(value, list):
        return [item for item in (substitute(item, props) for item in value) if item is not MISSING]
    return value


__all__ = ["BUILTIN_COMPONENTS", "UiComponent", "substitute"]
