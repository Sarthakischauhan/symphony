from __future__ import annotations

import hashlib
import re
import tomllib
from dataclasses import dataclass
from importlib.resources import files
from pathlib import Path
from typing import Any, Mapping

from rich.color import Color as RichColor
from rich.color import ColorParseError
from textual.color import Color as TextualColor

from coding_agent.config.paths import THEME_FILE, user_theme_path

ANSI_NAMES = frozenset({"black", "red", "green", "yellow", "blue", "magenta", "cyan", "white"})

_HEX = re.compile(r"^#([0-9a-fA-F]{3}|[0-9a-fA-F]{6})$")

_RGB = re.compile(r"^rgb\(\s*(\d{1,3})\s*,\s*(\d{1,3})\s*,\s*(\d{1,3})\s*\)$")

_ANSI = re.compile(r"^ansi:([a-z]+?)(Bright)?$")

_ANSI_256 = re.compile(r"^ansi256\(\s*(\d{1,3})\s*\)$")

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

EFFORT_PICKER_CSS = """
EffortPickerScreen { align: center bottom; background: transparent; }
#effort-pane {
    width: 100%;
    height: auto;
    margin: 0 $space-page;
    padding: 0 $space-inset-wide;
    background: $panel;
    border: round $panel-edge-focus;
}
#effort-title { height: 1; background: $panel; }
#effort-slider { height: 3; margin: $space-block 0; background: $panel; }
#effort-detail { height: auto; background: $panel; }
#effort-hint { height: auto; margin-top: $space-block; color: $muted; background: $panel; }
"""


@dataclass(frozen=True)
class SlotMapping:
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


class ThemeConfigError(ValueError):
    pass


@dataclass(frozen=True)
class ThemeDocument:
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
        return glue_css(glue_css(glue_css(self.chrome_css, self.tools_css), self.composer_css), THEME_PICKER_CSS + EFFORT_PICKER_CSS)


def parse_theme_color(value: str) -> str | None:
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
    if value.startswith("#"):
        return value
    try:
        return TextualColor.from_rich_color(RichColor.parse(value)).css
    except ColorParseError as exc:
        raise ValueError(f"{value!r} is not a color") from exc


def packaged_theme_path() -> Path:
    return Path(__file__).resolve().parent.parent / THEME_FILE


def resolve_theme_path(path: Path | None = None) -> Path:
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
    if extra.startswith("\n"):
        return prefix + extra
    if prefix.endswith("\n\n"):
        return prefix + extra
    if prefix.endswith("\n"):
        return prefix + "\n" + extra
    return prefix + "\n\n" + extra


def color_tokens(document: Mapping[str, Any]) -> dict[str, str]:
    colors = _string_table(_table(document, "colors"))
    missing = [key for key in SYMPHONY_COLOR_KEYS if key not in colors]
    if missing:
        raise ThemeConfigError("theme.toml [colors] missing: " + ", ".join(missing))
    return colors


def textual_variable_block(colors: Mapping[str, str], variables: Mapping[str, str]) -> str:
    if not variables:
        raise ThemeConfigError("theme.toml [css.variables] is empty")
    lines = ["/* Symphony dark theme. Palette tokens live in theme.toml. */"]
    for name, token in variables.items():
        if token not in colors:
            raise ThemeConfigError(f"[css.variables].{name} refers to unknown color {token!r}")
        lines.append(f"${name}: {textual_color(colors[token])};")
    return "\n".join(lines) + "\n\n"


def spacing_tokens(css: Mapping[str, Any]) -> dict[str, int]:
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
    if not spacing:
        return ""
    lines = ["/* Spacing scale in terminal cells. Values live in theme.toml [css.spacing]. */"]
    lines.extend(f"${SPACING_PREFIX}{name}: {cells};" for name, cells in spacing.items())
    return "\n".join(lines) + "\n\n"


def theme_signature(path: Path | None = None) -> tuple[str, tuple[int, int, str]] | None:
    try:
        resolved = resolve_theme_path(path)
        stat = resolved.stat()
        digest = hashlib.sha256(resolved.read_bytes()).hexdigest()
    except (OSError, ThemeConfigError):
        return None
    return (str(resolved), (stat.st_mtime_ns, stat.st_size, digest))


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
