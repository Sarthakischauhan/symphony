"""Mermaid fences in assistant markdown, drawn when the diagrams extra is installed."""

from __future__ import annotations

import re
from collections.abc import Callable
from functools import cache

from rich.text import Text

_MERMAID_FENCE = re.compile(r"```mermaid\s*\n(.*?)```", re.DOTALL | re.IGNORECASE)


@cache
def _termaid_renderer() -> Callable[[str], Text] | None:
    try:
        from termaid import render_rich
    except ImportError:
        return None
    return render_rich


def render_mermaid(content: str) -> tuple[str, tuple[Text, ...]]:
    diagrams: list[Text] = []

    def draw(match: re.Match[str]) -> str:
        source = match.group(1).strip()
        if not source:
            return match.group(0)
        render = _termaid_renderer()
        if render is None:
            return match.group(0)
        try:
            diagrams.append(render(source))
        except Exception as exc:  # noqa: BLE001
            diagrams.append(Text(f"Could not render diagram ({exc}).", style="#c67b82"))
        return ""

    return _MERMAID_FENCE.sub(draw, content).strip() or " ", tuple(diagrams)
