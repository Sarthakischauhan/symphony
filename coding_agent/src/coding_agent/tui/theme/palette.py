from __future__ import annotations

from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING, Mapping

from rich.style import Style
from rich.theme import Theme

from coding_agent.config.paths import DEFAULT_THEME, user_theme_path
from coding_agent.tui.theme.document import SYMPHONY_COLORS, apply_theme
from coding_agent.tui.theme.parse import (
    OPTIONAL_COLOR_FALLBACKS,
    OPTIONAL_COLOR_KEYS,
    PALETTE_VARIABLE_PREFIX,
    SYMPHONY_COLOR_KEYS,
    SYNTAX_MAPPINGS,
    TERMINAL_OWNED_TOKENS,
    UI_MAPPINGS,
    SlotMapping,
    ThemeDocument,
    load_theme,
    packaged_theme_path,
    parse_theme_color,
    textual_color,
)

if TYPE_CHECKING:
    from rich.markdown import Markdown

    from coding_agent.config.config import CodingAgentConfig
    from coding_agent.extensions.plugins.themes import PluginTheme


ANSI_BASES = frozenset({"dark-ansi", "light-ansi"})

KNOWN_TOKENS = frozenset((*SYMPHONY_COLOR_KEYS, *OPTIONAL_COLOR_KEYS))

_LIGHT = {
    "background": "#FAFAFA",
    "foreground": "#1F2328",
    "accent": "#7C3AED",
    "muted": "#6B7280",
    "muted_dim": "#8A929C",
    "edge": "#D4D8DD",
    "comment": "#8A929C",
    "keyword": "#CF222E",
    "type_keywords": "#CF222E",
    "string": "#1A7F37",
    "function": "#8250DF",
    "variable": "#1F2328",
    "number": "#B35900",
    "operator": "#6E7781",
    "punctuation": "#57606A",
    "type": "#953800",
    "tag": "#116329",
    "attribute": "#0550AE",
    "constant": "#0550AE",
    "surface": "#F0F2F4",
    "overlay": "#E1E4E8",
    "subtext": "#57606A",
    "panel_edge_focus": "#8C959F",
    "diff_added": "#DAFBE1",
    "diff_removed": "#FFEBE9",
}

_DARK_ANSI = {
    "background": "default",
    "foreground": "default",
    "accent": "bright_magenta",
    "muted": "bright_black",
    "muted_dim": "bright_black",
    "edge": "bright_black",
    "comment": "bright_black",
    "keyword": "red",
    "type_keywords": "red",
    "string": "green",
    "function": "blue",
    "variable": "default",
    "number": "yellow",
    "operator": "cyan",
    "punctuation": "bright_black",
    "type": "bright_yellow",
    "tag": "cyan",
    "attribute": "bright_blue",
    "constant": "bright_yellow",
    "surface": "black",
    "overlay": "bright_black",
    "subtext": "white",
    "panel_edge_focus": "bright_black",
    "diff_added": "default",
    "diff_removed": "default",
}

_LIGHT_ANSI = {
    **_DARK_ANSI,
    "accent": "magenta",
    "muted": "bright_black",
    "surface": "white",
    "overlay": "bright_white",
    "subtext": "black",
    "type": "yellow",
    "constant": "yellow",
    "attribute": "blue",
}


@dataclass(frozen=True)
class ThemePalette:
    name: str
    colors: dict[str, str]
    ansi: bool


class PaletteVariables:
    def get_css_variables(self) -> dict[str, str]:
        return {**super().get_css_variables(), **palette_variables(SYMPHONY_COLORS)}  # type: ignore[misc]


def palette_variables(colors: Mapping[str, str]) -> dict[str, str]:
    resolved = dict(colors)
    for key, fallback in OPTIONAL_COLOR_FALLBACKS.items():
        resolved.setdefault(key, colors[fallback])
    return {
        PALETTE_VARIABLE_PREFIX + key.replace("_", "-"): textual_color(resolved[key])
        for key in (*SYMPHONY_COLOR_KEYS, *OPTIONAL_COLOR_KEYS)
    }


def base_palette(base: str) -> dict[str, str]:
    table: Mapping[str, str]
    if base.startswith("light"):
        table = _LIGHT_ANSI if base in ANSI_BASES else _LIGHT
    else:
        table = _DARK_ANSI if base in ANSI_BASES else _dark()
    return dict(table)


def palette_for(theme: PluginTheme) -> ThemePalette:
    ansi = theme.base in ANSI_BASES
    colors = base_palette(theme.base)
    if theme.format == "claude":
        colors.update(_claude_colors(theme.colors, ansi))
    else:
        colors.update(_native_colors(theme.colors))
    return ThemePalette(theme.qualified_name, colors, ansi)


def markdown_styles(colors: Mapping[str, str]) -> dict[str, str]:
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
    from coding_agent.tui.syntax import SYMPHONY_CODE_THEME

    SYMPHONY_CODE_THEME.update(SYMPHONY_COLORS)
    SYMPHONY_RICH_THEME.styles.update({name: Style.parse(text) for name, text in markdown_styles(SYMPHONY_COLORS).items()})


def themed_markdown(markup: str, **kwargs: object) -> Markdown:
    from rich.markdown import Markdown

    from coding_agent.tui.syntax import SYMPHONY_CODE_THEME

    kwargs.setdefault("code_theme", SYMPHONY_CODE_THEME)
    kwargs.setdefault("inline_code_theme", SYMPHONY_CODE_THEME)
    return Markdown(markup, **kwargs)  # type: ignore[arg-type]


def selected_palette(config: CodingAgentConfig, workspace: Path) -> ThemePalette | None:
    if config.theme == DEFAULT_THEME:
        return None
    from coding_agent.commands.themes_cli import available_themes
    from coding_agent.extensions.plugins.themes import find_theme

    return palette_for(find_theme(available_themes(workspace, config), config.theme))


def effective_palette(palette: ThemePalette | None) -> ThemePalette | None:
    return None if user_theme_path().is_file() else palette


def load_active_theme(palette: ThemePalette | None) -> ThemeDocument:
    effective = effective_palette(palette)
    return load_theme() if effective is None else load_theme(palette=effective.colors)


def publish_theme(document: ThemeDocument) -> None:
    apply_theme(document)
    restyle()


@cache
def _dark() -> dict[str, str]:
    return dict(load_theme(packaged_theme_path()).colors)


def _claude_colors(slots: Mapping[str, str], ansi: bool) -> dict[str, str]:
    mappings: tuple[SlotMapping, ...] = UI_MAPPINGS if ansi else UI_MAPPINGS + SYNTAX_MAPPINGS
    resolved: dict[str, str] = {}
    for mapping in mappings:
        if ansi and mapping.token in TERMINAL_OWNED_TOKENS:
            continue
        for slot in mapping.slots:
            color = parse_theme_color(slots[slot]) if slot in slots else None
            if color is not None:
                resolved[mapping.token] = color
                break
    return resolved


def _native_colors(colors: Mapping[str, str]) -> dict[str, str]:
    parsed = {token: parse_theme_color(value) for token, value in colors.items() if token in KNOWN_TOKENS}
    return {token: color for token, color in parsed.items() if color is not None}
