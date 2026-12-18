from __future__ import annotations

from coding_agent.tui.theme.parse import ThemeDocument, load_theme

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
    SYMPHONY_COLORS.clear()
    SYMPHONY_COLORS.update(document.colors)
