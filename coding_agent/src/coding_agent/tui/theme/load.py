"""Load the Symphony TUI theme from ~/.symphony/theme.toml."""

from __future__ import annotations

import hashlib
import tomllib
from dataclasses import dataclass
from importlib.resources import files
from pathlib import Path
from typing import Any, Mapping

from coding_agent.config.paths import THEME_FILE, user_theme_path
from coding_agent.tui.theme.ansi_colors import textual_color
from coding_agent.tui.theme.picker_css import THEME_PICKER_CSS

PACKAGE_NAME = "coding_agent.tui.theme"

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

# Read by chrome, tools and syntax when present. A theme.toml without them still loads.
OPTIONAL_COLOR_KEYS = ("panel_edge_focus", "diff_added", "diff_removed")
# The required token an optional one stands in for when a theme leaves it out.
OPTIONAL_COLOR_FALLBACKS = {"panel_edge_focus": "edge", "diff_added": "surface", "diff_removed": "overlay"}

# Every palette token is a global Textual variable, ``$palette-<key>`` with ``_`` as ``-``.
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

# Mutable on purpose. Chrome reads these keys while it paints, so a live
# reload can replace the values without restarting the process. Do not
# rebind the dict; callers hold this same object.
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
    """Publish a parsed theme into the module globals the running TUI holds.

    ``SYMPHONY_COLORS`` is updated in place so widgets that imported the dict
    see the new tokens on their next paint. CSS strings are replaced for the
    next ``stylesheet`` read; already-mounted screens must reassign theirs.
    """
    SYMPHONY_COLORS.clear()
    SYMPHONY_COLORS.update(document.colors)
    global CHROME_CSS, TOOLS_CSS, COMPOSER_CSS, RESUME_CSS, ONBOARD_CSS
    global MODAL_BASE_CSS, CONTENT_MODAL_CSS, IMAGE_MODAL_CSS, DIFF_MODAL_CSS
    global EXTENSIONS_MODAL_CSS, LEARNING_MODAL_CSS
    global CONTEXT_MODAL_CSS, PROVIDER_MODAL_CSS, APP_CSS
    CHROME_CSS = document.chrome_css
    TOOLS_CSS = document.tools_css
    COMPOSER_CSS = document.composer_css
    RESUME_CSS = document.resume_css
    ONBOARD_CSS = document.onboard_css
    MODAL_BASE_CSS = document.modal_base_css
    CONTENT_MODAL_CSS = document.content_modal_css
    IMAGE_MODAL_CSS = document.image_modal_css
    DIFF_MODAL_CSS = document.diff_modal_css
    EXTENSIONS_MODAL_CSS = document.extensions_modal_css
    LEARNING_MODAL_CSS = document.learning_modal_css
    CONTEXT_MODAL_CSS = document.context_modal_css
    PROVIDER_MODAL_CSS = document.provider_modal_css
    APP_CSS = document.app_css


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
