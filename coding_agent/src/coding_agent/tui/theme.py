"""The TUI theme: the palette and CSS from theme.toml, plugin theme palettes, and Rich styles.

Precedence, highest first: the user's ~/.symphony/theme.toml, the theme chosen
with /theme (saved as ``theme`` in config.json), then the packaged default.
Colors are Rich color strings (hex, ANSI names, color(n)); ``textual_color``
converts them where a palette becomes CSS."""
from __future__ import annotations

import hashlib
import re
import tomllib
from dataclasses import dataclass
from functools import cache
from importlib.resources import files
from pathlib import Path
from typing import TYPE_CHECKING, Any, Mapping

from rich.color import Color as RichColor
from rich.color import ColorParseError
from rich.style import Style
from rich.theme import Theme
from textual.color import Color as TextualColor

from coding_agent.config.paths import DEFAULT_THEME, THEME_FILE, user_theme_path

if TYPE_CHECKING:
    from rich.markdown import Markdown

    from coding_agent.addons.plugins.themes import PluginTheme
    from coding_agent.config.config import CodingAgentConfig


ANSI_NAMES = frozenset({"black", "red", "green", "yellow", "blue", "magenta", "cyan", "white"})


_HEX = re.compile(r"^#([0-9a-fA-F]{3}|[0-9a-fA-F]{6})$")


_RGB = re.compile(r"^rgb\(\s*(\d{1,3})\s*,\s*(\d{1,3})\s*,\s*(\d{1,3})\s*\)$")


_ANSI = re.compile(r"^ansi:([a-z]+?)(Bright)?$")


_ANSI_256 = re.compile(r"^ansi256\(\s*(\d{1,3})\s*\)$")


def parse_theme_color(value: str) -> str | None:
    """Rich-compatible color for a Claude color value, or None when it is not a valid color.

    Accepts ``#rgb``, ``#rrggbb``, ``rgb(r,g,b)``, ``ansi:<name>`` / ``ansi:<name>Bright``
    and ``ansi256(n)``. Claude ignores invalid values at runtime, so callers drop None.
    """
    text = value.strip()
    if _HEX.match(text):
        digits = text[1:]
        if len(digits) == 3:
            digits = "".join(char * 2 for char in digits)
        return "#" + digits.lower()
    if rgb := _RGB.match(text):
        channels = [int(part) for part in rgb.groups()]
        if max(channels) > 255:
            return None
        return "#{:02x}{:02x}{:02x}".format(*channels)
    if named := _ANSI.match(text):
        name, bright = named.groups()
        if name not in ANSI_NAMES:
            return None
        return f"bright_{name}" if bright else name
    if indexed := _ANSI_256.match(text):
        number = int(indexed.group(1))
        return f"color({number})" if number <= 255 else None
    return None


def textual_color(value: str) -> str:
    """CSS color for a palette value. ANSI 0-15 and ``default`` stay terminal colors; 16-255 become their RGB."""
    if value.startswith("#"):
        return value
    try:
        return TextualColor.from_rich_color(RichColor.parse(value)).css
    except ColorParseError as exc:
        raise ValueError(f"{value!r} is not a color") from exc


@dataclass(frozen=True)
class SlotMapping:
    """A Symphony ``[colors]`` token and the Claude slots that can supply it, in order of preference."""

    token: str
    slots: tuple[str, ...]


UI_MAPPINGS = (
    SlotMapping("foreground", ("text",)),
    SlotMapping("muted", ("subtle",)),
    SlotMapping("muted_dim", ("inactive",)),
    SlotMapping("subtext", ("subtle",)),
    SlotMapping("edge", ("promptBorder",)),
    SlotMapping("panel_edge_focus", ("promptBorder",)),
    SlotMapping("accent", ("claude",)),
    SlotMapping("string", ("success",)),
    SlotMapping("keyword", ("error",)),
    SlotMapping("type_keywords", ("error",)),
    SlotMapping("number", ("warning",)),
    SlotMapping("diff_added", ("diffAdded",)),
    SlotMapping("diff_removed", ("diffRemoved",)),
    SlotMapping("overlay", ("selectionBg",)),
    SlotMapping("surface", ("userMessageBackground",)),
    SlotMapping("background", ("clawd_background",)),
)


SYNTAX_MAPPINGS = (
    SlotMapping("variable", ("text",)),
    SlotMapping("comment", ("subtle",)),
    SlotMapping("punctuation", ("subtle",)),
    SlotMapping("function", ("blue_FOR_SUBAGENTS_ONLY", "rainbow_blue")),
    SlotMapping("type", ("yellow_FOR_SUBAGENTS_ONLY", "rainbow_yellow")),
    SlotMapping("tag", ("cyan_FOR_SUBAGENTS_ONLY",)),
    SlotMapping("attribute", ("purple_FOR_SUBAGENTS_ONLY", "rainbow_indigo")),
    SlotMapping("constant", ("orange_FOR_SUBAGENTS_ONLY", "rainbow_orange")),
    SlotMapping("operator", ("pink_FOR_SUBAGENTS_ONLY", "rainbow_violet")),
)


TERMINAL_OWNED_TOKENS = frozenset({"background"})


PACKAGE_NAME = "coding_agent.tui"


SYMPHONY_COLOR_KEYS = (
    "background",
    "foreground",
    "accent",
    "muted",
    "muted_dim",
    "edge",
    "comment",
    "keyword",
    "type_keywords",
    "string",
    "function",
    "variable",
    "number",
    "operator",
    "punctuation",
    "type",
    "tag",
    "attribute",
    "constant",
    "surface",
    "overlay",
    "subtext",
)


OPTIONAL_COLOR_KEYS = ("panel_edge_focus", "diff_added", "diff_removed")


OPTIONAL_COLOR_FALLBACKS = {"panel_edge_focus": "edge", "diff_added": "surface", "diff_removed": "overlay"}


PALETTE_VARIABLE_PREFIX = "palette-"


SPACING_PREFIX = "space-"


CSS_SECTIONS = ("chrome", "tools", "composer", "resume", "onboard")


MODAL_SECTIONS = (
    "base",
    "content",
    "image",
    "diff",
    "extensions",
    "learning",
    "context",
    "provider",
)


# The /theme picker's styles join the app stylesheet, so they follow the theme being previewed.
THEME_PICKER_CSS = """
ThemePickerScreen { align: center bottom; background: transparent; }
#theme-pane {
    width: 100%;
    height: auto;
    margin: 0 $space-page;
    padding: $space-inset;
    background: $panel;
    border: round $panel-edge;
}
#theme-title { height: auto; color: $muted; background: $panel; }
#theme-list {
    height: auto;
    max-height: 9;
    background: $panel;
    border: none;
    padding: 0;
    scrollbar-size-vertical: 1;
    scrollbar-color: $accent;
    scrollbar-background: $panel;
}
#theme-list > .option-list--option { padding: 0 $space-inset; background: $panel; }
#theme-list > .option-list--option-highlighted { background: $panel-light; text-style: bold; }
#theme-list > .option-list--option-hover { background: $panel-light; }
#theme-sample { height: auto; padding: 0 $space-inset; background: $panel; }
"""


class ThemeConfigError(ValueError):
    """theme.toml is missing a required table, key, or color token."""


@dataclass(frozen=True)
class ThemeDocument:
    """Parsed theme.toml plus the assembled CSS strings the TUI imports."""

    source: str
    colors: dict[str, str]
    spacing: dict[str, int]
    chrome_css: str
    tools_css: str
    composer_css: str
    resume_css: str
    onboard_css: str
    modal_base_css: str
    content_modal_css: str
    image_modal_css: str
    diff_modal_css: str
    extensions_modal_css: str
    learning_modal_css: str
    context_modal_css: str
    provider_modal_css: str

    @property
    def app_css(self) -> str:
        return glue_css(glue_css(glue_css(self.chrome_css, self.tools_css), self.composer_css), THEME_PICKER_CSS)


def packaged_theme_path() -> Path:
    """Filesystem path of the theme.toml shipped next to this package."""
    return Path(__file__).with_name(THEME_FILE)


def resolve_theme_path(path: Path | None = None) -> Path:
    """Prefer an explicit path, then ~/.symphony/theme.toml, then the package copy."""
    if path is not None:
        resolved = Path(path)
        if not resolved.is_file():
            raise ThemeConfigError(f"theme file not found: {resolved}")
        return resolved
    user = user_theme_path()
    if user.is_file():
        return user
    packaged = packaged_theme_path()
    if packaged.is_file():
        return packaged
    raise ThemeConfigError(
        "theme.toml not found (no packaged copy and no ~/.symphony/theme.toml)"
    )


def load_theme(path: Path | None = None, *, palette: Mapping[str, str] | None = None) -> ThemeDocument:
    """Parse theme.toml and assemble the public color/CSS surface.

    ``palette`` replaces the ``[colors]`` of the packaged theme.toml, which then
    supplies the CSS. It is how a plugin theme reaches the TUI; the user's own
    ``~/.symphony/theme.toml`` is not consulted in that case.
    """
    if palette is not None:
        source, raw = _read_packaged_theme()
    else:
        source, raw = _read_theme(path)
    document = _parse_toml(source, raw)
    colors = color_tokens(document)
    if palette is not None:
        colors = {**colors, **palette}
    css = _table(document, "css", source=source)
    variables = _string_table(_table(css, "variables", source=source, label="css.variables"))
    spacing = spacing_tokens(css)
    sections = {name: _css_string(css, name, source=source) for name in CSS_SECTIONS}
    modal = _table(css, "modal", source=source, label="css.modal")
    modal_css = {name: _css_string(modal, name, source=source, label=f"css.modal.{name}") for name in MODAL_SECTIONS}
    chrome = textual_variable_block(colors, variables) + spacing_variable_block(spacing) + sections["chrome"]
    if ".turn-recap" not in sections["chrome"]:
        # Pre-recap user themes still need a card, including themes without a spacing scale.
        block = spacing.get("block", 1)
        gutter = spacing.get("gutter", 3)
        inset = spacing.get("inset-wide", 2)
        chrome = glue_css(chrome, f"""
.turn-recap {{
    width: 100%;
    height: auto;
    margin: {block} 0 0 {gutter};
    border-left: solid $palette-accent;
    background: $palette-surface;
    padding: 0 {inset};
    color: $palette-subtext;
}}
""")
    base = modal_css["base"]
    return ThemeDocument(
        source=source,
        colors={key: colors[key] for key in (*SYMPHONY_COLOR_KEYS, *OPTIONAL_COLOR_KEYS) if key in colors},
        spacing=spacing,
        chrome_css=chrome,
        tools_css=sections["tools"],
        composer_css=sections["composer"],
        resume_css=sections["resume"],
        onboard_css=glue_css(sections["resume"], sections["onboard"]),
        modal_base_css=base,
        content_modal_css=glue_css(base, modal_css["content"]),
        image_modal_css=glue_css(base, modal_css["image"]),
        diff_modal_css=glue_css(base, modal_css["diff"]),
        extensions_modal_css=glue_css(base, modal_css["extensions"]),
        learning_modal_css=glue_css(base, modal_css["learning"]),
        context_modal_css=glue_css(base, modal_css["context"]),
        provider_modal_css=glue_css(base, modal_css["provider"]),
    )


def glue_css(prefix: str, extra: str) -> str:
    """Join two CSS fragments with a blank line, matching the old Python constants."""
    if extra.startswith("\n"):
        return prefix + extra
    if prefix.endswith("\n\n"):
        return prefix + extra
    if prefix.endswith("\n"):
        return prefix + "\n" + extra
    return prefix + "\n\n" + extra


def color_tokens(document: Mapping[str, Any]) -> dict[str, str]:
    """Return every [colors] entry; required Symphony tokens must be present."""
    colors = _string_table(_table(document, "colors"))
    missing = [key for key in SYMPHONY_COLOR_KEYS if key not in colors]
    if missing:
        raise ThemeConfigError("theme.toml [colors] missing: " + ", ".join(missing))
    return colors


def textual_variable_block(colors: Mapping[str, str], variables: Mapping[str, str]) -> str:
    """Render Textual `$name: value;` declarations from [css.variables]."""
    if not variables:
        raise ThemeConfigError("theme.toml [css.variables] is empty")
    lines = ["/* Symphony dark theme. Palette tokens live in theme.toml. */"]
    for name, token in variables.items():
        if token not in colors:
            raise ThemeConfigError(f"[css.variables].{name} refers to unknown color {token!r}")
        lines.append(f"${name}: {textual_color(colors[token])};")
    return "\n".join(lines) + "\n\n"


def palette_variables(colors: Mapping[str, str]) -> dict[str, str]:
    """Textual variables for every palette token, ``$palette-background`` and so on.

    Screens add their CSS to the stylesheet once and never again, so a color written
    into that CSS keeps the theme the screen first opened with. A variable is
    resolved on every reparse, so CSS that names these follows a theme switch.
    Optional tokens a theme leaves out take their fallback, so CSS can always name them.
    """
    resolved = dict(colors)
    for key, fallback in OPTIONAL_COLOR_FALLBACKS.items():
        resolved.setdefault(key, colors[fallback])
    return {
        PALETTE_VARIABLE_PREFIX + key.replace("_", "-"): textual_color(resolved[key])
        for key in (*SYMPHONY_COLOR_KEYS, *OPTIONAL_COLOR_KEYS)
    }


class PaletteVariables:
    """App mixin: expose the active palette to all CSS as ``$palette-*`` variables.

    Textual calls ``get_css_variables`` when it builds and refreshes the stylesheet.
    After changing ``SYMPHONY_COLORS``, call ``stylesheet.set_variables`` with it again.
    """

    def get_css_variables(self) -> dict[str, str]:
        return {**super().get_css_variables(), **palette_variables(SYMPHONY_COLORS)}  # type: ignore[misc]


def spacing_tokens(css: Mapping[str, Any]) -> dict[str, int]:
    """Return [css.spacing] as cell counts; a theme without the table has no tokens."""
    table = css.get("spacing")
    if table is None:
        return {}
    if not isinstance(table, dict):
        raise ThemeConfigError("theme.toml [css.spacing] must be a table")
    tokens: dict[str, int] = {}
    for key, cells in table.items():
        if isinstance(cells, bool) or not isinstance(cells, int) or cells < 0:
            raise ThemeConfigError(
                f"theme.toml [css.spacing].{key} must be a non-negative integer"
            )
        tokens[str(key)] = cells
    return tokens


def spacing_variable_block(spacing: Mapping[str, int]) -> str:
    """Render spacing tokens as Textual `$space-<name>: <cells>;` declarations."""
    if not spacing:
        return ""
    lines = ["/* Spacing scale in terminal cells. Values live in theme.toml [css.spacing]. */"]
    lines.extend(f"${SPACING_PREFIX}{name}: {cells};" for name, cells in spacing.items())
    return "\n".join(lines) + "\n\n"


def _read_theme(path: Path | None) -> tuple[str, str]:
    if path is not None or user_theme_path().is_file():
        resolved = resolve_theme_path(path)
        return str(resolved), resolved.read_text(encoding="utf-8")
    return _read_packaged_theme()


def _read_packaged_theme() -> tuple[str, str]:
    packaged = packaged_theme_path()
    if packaged.is_file():
        return str(packaged), packaged.read_text(encoding="utf-8")
    resource = files(PACKAGE_NAME).joinpath(THEME_FILE)
    return f"package:{THEME_FILE}", resource.read_text(encoding="utf-8")


def _parse_toml(source: str, raw: str) -> dict[str, Any]:
    try:
        document = tomllib.loads(raw)
    except tomllib.TOMLDecodeError as exc:
        raise ThemeConfigError(f"invalid TOML in {source}: {exc}") from exc
    if not isinstance(document, dict):
        raise ThemeConfigError(f"{source} must be a TOML table")
    return document


def _table(
    document: Mapping[str, Any],
    key: str,
    *,
    source: str = "theme.toml",
    label: str | None = None,
) -> dict[str, Any]:
    name = label or key
    value = document.get(key)
    if not isinstance(value, dict):
        raise ThemeConfigError(f"{source} is missing [{name}]")
    return value


def _string_table(table: Mapping[str, Any]) -> dict[str, str]:
    values: dict[str, str] = {}
    for key, value in table.items():
        if not isinstance(value, str) or not value:
            raise ThemeConfigError(f"theme.toml {key!r} must be a non-empty string")
        values[str(key)] = value
    return values


def _css_string(
    table: Mapping[str, Any],
    key: str,
    *,
    source: str,
    label: str | None = None,
) -> str:
    name = label or f"css.{key}"
    value = table.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ThemeConfigError(f"{source} is missing a non-empty [{name}] string")
    return value


_DEFAULT = load_theme()


SYMPHONY_COLORS = dict(_DEFAULT.colors)


CHROME_CSS = _DEFAULT.chrome_css


TOOLS_CSS = _DEFAULT.tools_css


COMPOSER_CSS = _DEFAULT.composer_css


RESUME_CSS = _DEFAULT.resume_css


ONBOARD_CSS = _DEFAULT.onboard_css


MODAL_BASE_CSS = _DEFAULT.modal_base_css


CONTENT_MODAL_CSS = _DEFAULT.content_modal_css


IMAGE_MODAL_CSS = _DEFAULT.image_modal_css


DIFF_MODAL_CSS = _DEFAULT.diff_modal_css


EXTENSIONS_MODAL_CSS = _DEFAULT.extensions_modal_css


LEARNING_MODAL_CSS = _DEFAULT.learning_modal_css


CONTEXT_MODAL_CSS = _DEFAULT.context_modal_css


PROVIDER_MODAL_CSS = _DEFAULT.provider_modal_css


APP_CSS = _DEFAULT.app_css


def apply_theme(document: ThemeDocument) -> None:
    """Make ``document``'s colors the ones every widget paints with.

    ``SYMPHONY_COLORS`` is updated in place because widgets hold the dict. CSS
    follows a switch through the ``$palette-*`` variables, not these strings.
    """
    SYMPHONY_COLORS.clear()
    SYMPHONY_COLORS.update(document.colors)


def theme_signature(path: Path | None = None) -> tuple[str, tuple[int, int, str]] | None:
    """Identity of the theme file currently in effect, or None when unreadable.

    The second item is ``(st_mtime_ns, st_size, sha256 of the bytes)``. The
    mtime alone misses a rewrite that lands in the same filesystem timestamp
    tick, and the size misses a same-length edit such as a changed hex color,
    so the content digest decides those. The file is a few KB, so hashing it
    on every poll is cheap.
    """
    try:
        resolved = resolve_theme_path(path)
        stat = resolved.stat()
        digest = hashlib.sha256(resolved.read_bytes()).hexdigest()
    except (OSError, ThemeConfigError):
        return None
    return (str(resolved), (stat.st_mtime_ns, stat.st_size, digest))




ANSI_BASES = frozenset({"dark-ansi", "light-ansi"})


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


@cache
def _dark() -> dict[str, str]:
    return dict(load_theme(packaged_theme_path()).colors)


def base_palette(base: str) -> dict[str, str]:
    """A copy of the palette for a Claude ``base``; daltonized variants use the plain dark or light one."""
    table: Mapping[str, str]
    if base.startswith("light"):
        table = _LIGHT_ANSI if base in ANSI_BASES else _LIGHT
    else:
        table = _DARK_ANSI if base in ANSI_BASES else _dark()
    return dict(table)


KNOWN_TOKENS = frozenset((*SYMPHONY_COLOR_KEYS, *OPTIONAL_COLOR_KEYS))


@dataclass(frozen=True)
class ThemePalette:
    """A theme ready to publish: complete ``[colors]`` and whether the terminal's palette is in use."""

    name: str
    colors: dict[str, str]
    ansi: bool


def palette_for(theme: PluginTheme) -> ThemePalette:
    ansi = theme.base in ANSI_BASES
    colors = base_palette(theme.base)
    if theme.format == "claude":
        colors.update(_claude_colors(theme.colors, ansi))
    else:
        colors.update(_native_colors(theme.colors))
    return ThemePalette(theme.qualified_name, colors, ansi)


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
    from coding_agent.tui.syntax import SYMPHONY_CODE_THEME

    SYMPHONY_CODE_THEME.update(SYMPHONY_COLORS)
    SYMPHONY_RICH_THEME.styles.update({name: Style.parse(text) for name, text in markdown_styles(SYMPHONY_COLORS).items()})


def themed_markdown(markup: str, **kwargs: object) -> Markdown:
    """Build Rich Markdown using Symphony's syntax theme (not Rich's monokai default).

    rich.markdown (with markdown-it) loads here, on the first finished reply.
    """
    from rich.markdown import Markdown

    from coding_agent.tui.syntax import SYMPHONY_CODE_THEME

    kwargs.setdefault("code_theme", SYMPHONY_CODE_THEME)
    kwargs.setdefault("inline_code_theme", SYMPHONY_CODE_THEME)
    return Markdown(markup, **kwargs)  # type: ignore[arg-type]


def selected_palette(config: CodingAgentConfig, workspace: Path) -> ThemePalette | None:
    """The palette of the theme ``config`` chose; None for the default. ``ValueError`` when it no longer exists."""
    if config.theme == DEFAULT_THEME:
        return None
    # Plugin discovery loads only when a plugin theme is selected.
    from coding_agent.addons.plugins.themes import find_theme
    from coding_agent.commands.themes_cli import available_themes

    return palette_for(find_theme(available_themes(workspace, config), config.theme))


def effective_palette(palette: ThemePalette | None) -> ThemePalette | None:
    """``palette`` unless the user's own theme.toml overrides it."""
    return None if user_theme_path().is_file() else palette


def load_active_theme(palette: ThemePalette | None) -> ThemeDocument:
    """The document to show for the chosen ``palette``, after the user's theme.toml has its say."""
    effective = effective_palette(palette)
    return load_theme() if effective is None else load_theme(palette=effective.colors)


def publish_theme(document: ThemeDocument) -> None:
    """Make ``document`` the theme the TUI's shared color tables, syntax and Markdown styles read."""
    apply_theme(document)
    restyle()
