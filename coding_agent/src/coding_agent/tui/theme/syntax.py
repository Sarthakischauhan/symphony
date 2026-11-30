"""Syntax highlighting over the active palette, for code blocks, diffs and the theme picker.

Pygments and ``rich.syntax`` load with this module: on the first highlighted
code, not with the TUI's first paint. ``SYMPHONY_CODE_THEME`` is created once
and updated in place by ``theme.style.restyle``, because widgets hold it.
"""

from __future__ import annotations

from typing import Mapping

from pygments.token import (
    Comment,
    Error,
    Generic,
    Keyword,
    Name,
    Number,
    Operator,
    Punctuation,
    String,
    Text,
    _TokenType,
)
from rich.style import Style
from rich.syntax import SyntaxTheme

from coding_agent.tui.theme.load import SYMPHONY_COLORS


def syntax_styles(colors: Mapping[str, str]) -> dict[_TokenType, Style]:
    """Pygments token -> Rich style for a palette. Added and removed lines use the diff backgrounds."""
    added = colors.get("diff_added", colors["surface"])
    removed = colors.get("diff_removed", colors["overlay"])
    parse = Style.parse
    return {
        Text: parse(colors["foreground"]),
        Text.Whitespace: parse(colors["punctuation"]),
        Comment: parse("italic " + colors["comment"]),
        Comment.Preproc: parse(colors["comment"]),
        Keyword: parse(colors["keyword"]),
        Keyword.Type: parse(colors["type_keywords"]),
        Operator: parse(colors["operator"]),
        Punctuation: parse(colors["punctuation"]),
        Name: parse(colors["variable"]),
        Name.Builtin: parse(colors["constant"]),
        Name.Class: parse("bold " + colors["type"]),
        Name.Decorator: parse(colors["attribute"]),
        Name.Exception: parse(colors["keyword"]),
        Name.Function: parse(colors["function"]),
        Name.Namespace: parse(colors["type"]),
        Name.Tag: parse(colors["tag"]),
        Name.Variable: parse(colors["variable"]),
        String: parse(colors["string"]),
        String.Doc: parse("italic " + colors["comment"]),
        Number: parse(colors["number"]),
        Generic.Deleted: parse(colors["keyword"] + " on " + removed),
        Generic.Inserted: parse(colors["string"] + " on " + added),
        Generic.Heading: parse("bold " + colors["foreground"]),
        Generic.Subheading: parse(colors["subtext"]),
        Error: parse(colors["keyword"] + " on " + colors["overlay"]),
    }


class PaletteSyntaxTheme(SyntaxTheme):
    """Rich syntax theme over a palette. ``update`` swaps the palette without replacing the object."""

    def __init__(self, colors: Mapping[str, str]) -> None:
        self._styles: dict[_TokenType, Style] = {}
        self._background = Style()
        self.update(colors)

    def update(self, colors: Mapping[str, str]) -> None:
        self._styles = syntax_styles(colors)
        self._background = Style.parse("on " + colors["background"])

    def get_style_for_token(self, token_type: _TokenType) -> Style:
        """The style of the closest ancestor token that has one; plain text otherwise."""
        token: _TokenType | None = token_type
        while token is not None:
            style = self._styles.get(token)
            if style is not None:
                return style
            token = token.parent
        return self._styles[Text]

    def get_background_style(self) -> Style:
        return self._background


SYMPHONY_CODE_THEME = PaletteSyntaxTheme(SYMPHONY_COLORS)
