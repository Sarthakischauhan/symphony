"""Color tokens and Textual CSS for the coding-agent TUI.

Exports load on first use, so the first paint does not load Pygments with the
syntax theme.
"""

from __future__ import annotations

from coding_agent._lazy import resolve

# typing costs ~10 ms to import; type checkers treat a module-level
# TYPE_CHECKING = False the same as typing's.
TYPE_CHECKING = False
if TYPE_CHECKING:
    from typing import Any

    from coding_agent.tui.theme.load import (
        APP_CSS,
        CHROME_CSS,
        COMPOSER_CSS,
        CONTENT_MODAL_CSS,
        CONTEXT_MODAL_CSS,
        DIFF_MODAL_CSS,
        EXTENSIONS_MODAL_CSS,
        IMAGE_MODAL_CSS,
        LEARNING_MODAL_CSS,
        MODAL_BASE_CSS,
        ONBOARD_CSS,
        PROVIDER_MODAL_CSS,
        RESUME_CSS,
        SYMPHONY_COLORS,
        TOOLS_CSS,
        PaletteVariables,
        palette_variables,
    )
    from coding_agent.tui.theme.style import SYMPHONY_RICH_THEME, restyle, themed_markdown
    from coding_agent.tui.theme.syntax import SYMPHONY_CODE_THEME, PaletteSyntaxTheme

_EXPORTS = {
    "APP_CSS": ("coding_agent.tui.theme.load", "APP_CSS"),
    "CHROME_CSS": ("coding_agent.tui.theme.load", "CHROME_CSS"),
    "COMPOSER_CSS": ("coding_agent.tui.theme.load", "COMPOSER_CSS"),
    "CONTENT_MODAL_CSS": ("coding_agent.tui.theme.load", "CONTENT_MODAL_CSS"),
    "CONTEXT_MODAL_CSS": ("coding_agent.tui.theme.load", "CONTEXT_MODAL_CSS"),
    "DIFF_MODAL_CSS": ("coding_agent.tui.theme.load", "DIFF_MODAL_CSS"),
    "EXTENSIONS_MODAL_CSS": ("coding_agent.tui.theme.load", "EXTENSIONS_MODAL_CSS"),
    "IMAGE_MODAL_CSS": ("coding_agent.tui.theme.load", "IMAGE_MODAL_CSS"),
    "LEARNING_MODAL_CSS": ("coding_agent.tui.theme.load", "LEARNING_MODAL_CSS"),
    "MODAL_BASE_CSS": ("coding_agent.tui.theme.load", "MODAL_BASE_CSS"),
    "ONBOARD_CSS": ("coding_agent.tui.theme.load", "ONBOARD_CSS"),
    "PROVIDER_MODAL_CSS": ("coding_agent.tui.theme.load", "PROVIDER_MODAL_CSS"),
    "RESUME_CSS": ("coding_agent.tui.theme.load", "RESUME_CSS"),
    "SYMPHONY_COLORS": ("coding_agent.tui.theme.load", "SYMPHONY_COLORS"),
    "TOOLS_CSS": ("coding_agent.tui.theme.load", "TOOLS_CSS"),
    "PaletteVariables": ("coding_agent.tui.theme.load", "PaletteVariables"),
    "palette_variables": ("coding_agent.tui.theme.load", "palette_variables"),
    "SYMPHONY_RICH_THEME": ("coding_agent.tui.theme.style", "SYMPHONY_RICH_THEME"),
    "restyle": ("coding_agent.tui.theme.style", "restyle"),
    "themed_markdown": ("coding_agent.tui.theme.style", "themed_markdown"),
    "SYMPHONY_CODE_THEME": ("coding_agent.tui.theme.syntax", "SYMPHONY_CODE_THEME"),
    "PaletteSyntaxTheme": ("coding_agent.tui.theme.syntax", "PaletteSyntaxTheme"),
}

__all__ = [
    "APP_CSS",
    "CHROME_CSS",
    "COMPOSER_CSS",
    "CONTENT_MODAL_CSS",
    "CONTEXT_MODAL_CSS",
    "DIFF_MODAL_CSS",
    "EXTENSIONS_MODAL_CSS",
    "IMAGE_MODAL_CSS",
    "LEARNING_MODAL_CSS",
    "MODAL_BASE_CSS",
    "ONBOARD_CSS",
    "PROVIDER_MODAL_CSS",
    "RESUME_CSS",
    "SYMPHONY_CODE_THEME",
    "SYMPHONY_COLORS",
    "SYMPHONY_RICH_THEME",
    "PaletteSyntaxTheme",
    "PaletteVariables",
    "TOOLS_CSS",
    "palette_variables",
    "restyle",
    "themed_markdown",
]


def __getattr__(name: str) -> Any:
    return resolve(globals(), name, _EXPORTS)
