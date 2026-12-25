"""Where Symphony keeps its settings, and the one setting the TUI paints with.

Plain stdlib, so the TUI can find the theme for its first paint without
loading the settings model (pydantic and ``core_harness``).
"""

from __future__ import annotations

import json
import os
from pathlib import Path

SPAWN_SETTINGS_NAME = "config.json"
DEFAULT_THEME = "default"
THEME_FILE = "theme.toml"
STATS_FILE = "stats.json"


def symphony_dir() -> Path:
    """Return the user-wide Symphony data/config directory.

    ``SYMPHONY_HOME`` can point directly at that directory without changing
    the process home. Cargo and other tools must keep the user's real home.
    """
    override = os.environ.get("SYMPHONY_HOME", "").strip()
    if override:
        return Path(override).expanduser().resolve()
    return (Path.home() / ".symphony").expanduser().resolve()


def user_theme_path() -> Path:
    """The user's own ``theme.toml`` in the Symphony home. When it exists it overrides every other theme."""
    return symphony_dir() / THEME_FILE


def stats_path() -> Path:
    return symphony_dir() / STATS_FILE


def spawn_settings_path(workspace: str | Path | None = None) -> Path:
    """Return the user-wide config file path.

    Configuration is shared across projects. ``workspace`` is ignored and kept
    only so existing callers do not need to change.
    """
    del workspace
    return symphony_dir() / SPAWN_SETTINGS_NAME


def saved_theme() -> str:
    """The ``theme`` saved in config.json, read without validating the rest.

    ``DEFAULT_THEME`` when the file, the key or a string value is missing or
    the file is not JSON; loading the full settings reports those problems.
    """
    try:
        payload = json.loads(spawn_settings_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return DEFAULT_THEME
    theme = payload.get("theme") if isinstance(payload, dict) else None
    return theme if isinstance(theme, str) else DEFAULT_THEME
