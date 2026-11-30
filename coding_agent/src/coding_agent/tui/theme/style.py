"""Rich glue for tokens loaded from theme.toml: markdown styles, and restyling.

The Rich theme here and the syntax theme in ``theme.syntax`` are created once
and updated in place by ``restyle``, because widgets hold references to them.
Colors are Rich colors (hex or terminal ANSI names).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Mapping

from rich.style import Style
from rich.theme import Theme

from coding_agent.tui.theme.load import SYMPHONY_COLORS

if TYPE_CHECKING:
    from rich.markdown import Markdown


def markdown_styles(colors: Mapping[str, str]) -> dict[str, str]:
    """Rich style names Markdown renders with, for a palette."""
    return {
        "markdown.paragraph": colors["foreground"],
        "markdown.text": colors["foreground"],
        "markdown.h1": "bold " + colors["foreground"],
        "markdown.h2": "bold " + colors["attribute"],
        "markdown.h3": "bold " + colors["tag"],
        "markdown.h4": "italic " + colors["subtext"],
        "markdown.h5": "italic " + colors["comment"],
        "markdown.h6": "dim " + colors["comment"],
        "markdown.block_quote": colors["string"],
        "markdown.list": colors["foreground"],
        "markdown.item.bullet": "bold " + colors["function"],
        "markdown.item.number": colors["function"],
        "markdown.code": "bold " + colors["tag"],
        "markdown.link": colors["function"],
        "markdown.link_url": "underline " + colors["attribute"],
        "markdown.table.border": colors["punctuation"],
        "markdown.table.header": "bold " + colors["attribute"],
        "markdown.kbd": "bold " + colors["type"],
    }


SYMPHONY_RICH_THEME = Theme(markdown_styles(SYMPHONY_COLORS), inherit=True)


def restyle() -> None:
    """Point the syntax and Markdown styles at the colors now in ``SYMPHONY_COLORS``."""
    from coding_agent.tui.theme.syntax import SYMPHONY_CODE_THEME

    SYMPHONY_CODE_THEME.update(SYMPHONY_COLORS)
    SYMPHONY_RICH_THEME.styles.update({name: Style.parse(text) for name, text in markdown_styles(SYMPHONY_COLORS).items()})


def themed_markdown(markup: str, **kwargs: object) -> Markdown:
    """Build Rich Markdown using Symphony's syntax theme (not Rich's monokai default).

    rich.markdown (with markdown-it) loads here, on the first finished reply.
    """
    from rich.markdown import Markdown

    from coding_agent.tui.theme.syntax import SYMPHONY_CODE_THEME

    kwargs.setdefault("code_theme", SYMPHONY_CODE_THEME)
    kwargs.setdefault("inline_code_theme", SYMPHONY_CODE_THEME)
    return Markdown(markup, **kwargs)  # type: ignore[arg-type]
