"""Theme switching and live theme.toml reloads, mixed into CodingAgentApp."""

from __future__ import annotations

from typing import TYPE_CHECKING

from coding_agent.config.paths import DEFAULT_THEME, saved_theme
from coding_agent.tui.chrome.topbar import TopBar
from coding_agent.tui.theme.style import SYMPHONY_RICH_THEME
from coding_agent.tui.theme.active import effective_palette, load_active_theme, publish_theme, selected_palette
from coding_agent.tui.theme.load import ThemeConfigError, theme_signature

if TYPE_CHECKING:
    from coding_agent.tui.theme.load import ThemeDocument
    from coding_agent.tui.theme.plugin_palette import ThemePalette


class ThemeSurface:
    """Applies the saved theme, ``/theme`` choices and theme.toml edits to the running app."""

    def _restore_selected_theme(self) -> None:
        """Apply the theme saved in config. One that no longer exists falls back to the default with a notice."""
        if saved_theme() == DEFAULT_THEME:
            return
        try:
            palette = selected_palette(self.config, self.workspace)
        except ValueError as exc:
            self.add_notice(f"Theme {self.config.theme!r} is unavailable ({exc}); using the default.", "warning")
            return
        if palette is not None:
            self.show_theme(palette)

    def show_theme(self, palette: ThemePalette | None) -> None:
        """Repaint the TUI with a plugin theme's palette (None is Symphony's default).

        The user's own theme.toml still wins, so this may change nothing on screen.
        Text already in the transcript keeps the colors it was written with.
        """
        self._palette = palette
        self._apply_document(load_active_theme(palette))
        self._theme_signature = theme_signature()

    def _reload_theme_if_changed(self) -> None:
        """Repaint when ~/.symphony/theme.toml (or the packaged fallback) changes.

        A half-written or invalid file is ignored so a save in progress does
        not blank the running session. The previous theme stays up.
        """
        signature = theme_signature()
        if signature is None or signature == self._theme_signature:
            return
        try:
            document = load_active_theme(self._palette)
        except (OSError, ThemeConfigError):
            return
        self._apply_document(document)
        self._theme_signature = signature

    def _apply_document(self, document: ThemeDocument) -> None:
        publish_theme(document)
        # ANSI themes hand their terminal colors to the terminal; others convert them to RGB.
        palette = effective_palette(self._palette)
        self.ansi_color = palette is not None and palette.ansi
        # A console copies a theme's styles when it is pushed, so push the updated one again.
        self.console.pop_theme()
        self.console.push_theme(SYMPHONY_RICH_THEME, inherit=True)
        # reparse() rereads whatever is already stored. Replace the app's source
        # first, or an edit to the CSS body never reaches the widgets. Widget and
        # screen sources stay: an open picker keeps its own styles.
        sources = self.stylesheet.source
        for key in [key for key, source in sources.items() if source.content == self._applied_css]:
            del sources[key]
        self.stylesheet.add_source(document.app_css, is_default_css=True)
        self._applied_css = document.app_css
        # Screen CSS names the palette as $palette-* variables; give them the new colors.
        self.stylesheet.set_variables(self.get_css_variables())
        self.stylesheet.reparse()
        for screen in self.screen_stack:
            self.stylesheet.update(screen)
            # Code views bake their colours in when built, so rebuild an open drawer.
            from coding_agent.tui.tools.modal import ToolCallModal

            if isinstance(screen, ToolCallModal):
                screen.restyle()
        self.refresh(repaint=True, layout=True)
        for topbar in self.query(TopBar):
            topbar.refresh_theme()
        self._set_status("")
