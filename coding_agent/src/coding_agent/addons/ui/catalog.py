"""The parts and components ``generate_ui`` accepts, and the expansion of components into parts."""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Callable, Iterable
from typing import Any

from core_harness import UiComponentSpec

from coding_agent.addons.ui.components import BUILTIN_COMPONENTS, UiComponent, substitute
from coding_agent.addons.ui.parts import PARTS

logger = logging.getLogger(__name__)

MAX_ELEMENTS = 200
MAX_SPEC_BYTES = 64_000
MAX_EXPANSIONS = 100
COMPONENT_NAME = re.compile(r"^[A-Z][A-Za-z0-9]{1,39}$")
# Terminal control characters (escape sequences in particular) never reach the screen.
UNSAFE_TEXT = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")


class UiCatalog:
    """Built-in components plus those user addons register (read fresh, so ``/reload`` applies)."""

    def __init__(self, extra: Callable[[], Iterable[UiComponent]] = tuple) -> None:
        self.extra = extra

    def components(self) -> dict[str, UiComponent]:
        found = {component.name: component for component in BUILTIN_COMPONENTS}
        for component in self.extra():
            # A user component never shadows a part or a built-in component.
            if component.name not in PARTS and component.name not in found:
                found[component.name] = component
        return found

    def describe(self) -> str:
        return " ".join(component.describe() for component in self.components().values())

    def expand(self, spec: dict[str, Any]) -> dict[str, Any]:
        """``spec`` with every component replaced by its parts. Raises ``ValueError`` on a bad spec."""
        problems = shape_problems(spec)
        if problems:
            raise ValueError("; ".join(problems[:5]))
        components = self.components()
        elements: dict[str, Any] = {key: dict(element) for key, element in spec["elements"].items()}
        expansions = 0
        while True:
            pending = [key for key, element in elements.items() if element.get("type") in components]
            if not pending:
                break
            for key in pending:
                expansions += 1
                if expansions > MAX_EXPANSIONS:
                    raise ValueError(f"components expand more than {MAX_EXPANSIONS} times; is one made of itself?")
                elements = _expand_one(elements, key, components[elements[key]["type"]])
            if len(elements) > MAX_ELEMENTS:
                raise ValueError(f"spec has more than {MAX_ELEMENTS} elements once components are expanded")
        expanded = {**spec, "elements": elements}
        problems = part_problems(expanded)
        if problems:
            raise ValueError("; ".join(problems[:5]))
        return expanded


def _expand_one(elements: dict[str, Any], key: str, component: UiComponent) -> dict[str, Any]:
    instance = elements[key]
    props = instance.get("props") or {}
    template = substitute(component.spec, props if isinstance(props, dict) else {})
    root = template["root"]
    rename = {name: key if name == root else f"{key}.{name}" for name in template["elements"]}
    out = {name: element for name, element in elements.items() if name != key}
    for name, element in template["elements"].items():
        element = dict(element)
        children = [rename.get(child, child) for child in element.get("children", [])]
        if element.pop("slot", False):
            children += list(instance.get("children", []))
        if children:
            element["children"] = children
        if name == root:
            for extra in ("visible", "repeat"):
                if extra in instance:
                    element[extra] = instance[extra]
            if isinstance(instance.get("on"), dict):
                element["on"] = {**(element.get("on") or {}), **instance["on"]}
        out[rename[name]] = element
    return out


def shape_problems(spec: Any) -> list[str]:
    """What keeps ``spec`` from being a spec at all: root, elements, children, size and unsafe text."""
    if not isinstance(spec, dict):
        return ["spec must be an object"]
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
        children = element.get("children", [])
        if not isinstance(children, list) or any(child not in elements for child in children):
            problems.append(f"element {key!r} lists children that are not element keys")
    if unsafe_text(spec):
        problems.append("spec text contains terminal control characters")
    return problems


def part_problems(spec: dict[str, Any]) -> list[str]:
    problems = []
    for key, element in spec["elements"].items():
        kind = element.get("type")
        if kind not in PARTS:
            problems.append(f"element {key!r} has unknown type {kind!r}")
    return problems


def unsafe_text(value: Any) -> bool:
    if isinstance(value, str):
        return UNSAFE_TEXT.search(value) is not None
    if isinstance(value, dict):
        return any(unsafe_text(key) or unsafe_text(item) for key, item in value.items())
    if isinstance(value, list):
        return any(unsafe_text(item) for item in value)
    return False


def _bindings(value: Any) -> list[Any]:
    return value if isinstance(value, list) else [value]


def actions_in(spec: dict[str, Any]) -> set[str]:
    """The action names some element runs."""
    found: set[str] = set()
    for element in spec.get("elements", {}).values():
        on = element.get("on") if isinstance(element, dict) else None
        for binding in (on or {}).values() if isinstance(on, dict) else ():
            found.update(item["action"] for item in _bindings(binding)
                         if isinstance(item, dict) and isinstance(item.get("action"), str))
    return found


def component_problems(component: UiComponent) -> list[str]:
    """Why a component a user addon registers cannot be used."""
    if not COMPONENT_NAME.match(component.name):
        return [f"component name {component.name!r} must be CamelCase letters and digits"]
    if component.name in PARTS:
        return [f"component {component.name!r} has the name of a part"]
    problems = shape_problems(component.spec)
    elements = component.spec.get("elements") if isinstance(component.spec, dict) else None
    if isinstance(elements, dict) and sum(bool(e.get("slot")) for e in elements.values() if isinstance(e, dict)) > 1:
        problems.append("at most one element can be the slot")
    return problems


def user_components(specs: Iterable[UiComponentSpec]) -> list[UiComponent]:
    """The components user addons registered that can be used; the rest are logged and skipped."""
    usable = []
    for spec in specs:
        component = UiComponent(spec.name, spec.description or spec.name, dict(spec.spec), dict(spec.props), "addon")
        problems = component_problems(component)
        if problems:
            logger.warning("skipping ui component %s: %s", spec.name, "; ".join(problems))
            continue
        usable.append(component)
    return usable


__all__ = ["user_components", "MAX_ELEMENTS", "UiCatalog", "actions_in", "component_problems", "shape_problems", "unsafe_text"]
