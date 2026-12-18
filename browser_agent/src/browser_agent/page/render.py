from __future__ import annotations

import re

from browser_agent.page.models import Element, Observation

_SECRET_NAME = re.compile(r"password|passcode|secret|\botp\b|\bpin\b|cvv|card", re.IGNORECASE)


def render_page(observation: Observation) -> str:
    lines = [f"URL: {observation.url}", f"Title: {observation.title}"]
    if observation.elements:
        lines.append("Elements:")
        lines.extend(f"  {label(element)}" for element in observation.elements)
    else:
        lines.append("Elements: none")
    lines.append("Page text:")
    lines.append(observation.text[:4000] or "(empty)")
    return "\n".join(lines)


def label(element: Element) -> str:
    bits = f"[{element.index}] {element.role} {element.name}".strip()
    shown = shown_value(element)
    if shown or element.kind == "type":
        bits += f" · {shown or 'empty'}"
    if element.kind == "select" and element.options:
        bits += " · options " + ", ".join(element.options[:6])
    return bits[:180]


def shown_value(element: Element) -> str:
    if element.value and (element.secret or _SECRET_NAME.search(element.name)):
        return "***"
    return element.value
