"""An assistant reply's markdown and mermaid diagrams, built the first time the reply renders."""

from __future__ import annotations

import re

from rich.console import Console, ConsoleOptions, Group, RenderResult
from rich.text import Text

from coding_agent.tui.theme.style import themed_markdown

_MERMAID_FENCE = re.compile(r"```mermaid\s*\n(.*?)```", re.DOTALL | re.IGNORECASE)


class DeferredMarkdown:
    """Assistant markdown (and mermaid diagrams), parsed when first rendered.

    Restored and parked rows that are never scrolled into view never parse.
    """

    def __init__(self, source: str) -> None:
        self.source = source
        self._built: Group | None = None

    def build(self) -> Group:
        """The parsed markdown and drawn diagrams; parsed on the first call, then reused."""
        if self._built is None:
            prose, diagrams = render_mermaid(self.source)
            self._built = Group(themed_markdown(prose), *diagrams)
        return self._built

    def __rich_console__(self, console: Console, options: ConsoleOptions) -> RenderResult:
        yield self.build()


def render_mermaid(content: str) -> tuple[str, tuple[Text, ...]]:
    """Replace ```mermaid fences with termaid diagrams. The rest stays markdown."""
    diagrams: list[Text] = []

    def draw(match: re.Match[str]) -> str:
        source = match.group(1).strip()
        if not source:
            return match.group(0)
        try:
            from termaid import render_rich

            diagrams.append(render_rich(source))
        except Exception as exc:  # noqa: BLE001
            diagrams.append(Text(f"Could not render diagram ({exc}).", style="#c67b82"))
        return ""

    return _MERMAID_FENCE.sub(draw, content).strip() or " ", tuple(diagrams)
