"""Terminal window title, icon, and attention sounds for the TUI."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import unicodedata
from pathlib import Path
from typing import Mapping, Sequence

from coding_agent.config.paths import symphony_dir

PUSH_TITLE = "\x1b[22;0t"

POP_TITLE = "\x1b[23;0t"

BELL = "\x07"

TITLE_ICON = "🎼"

TITLE_MAX_CHARS = 80

ITERM2_ICON_ASSET = Path(__file__).resolve().parents[2] / "assets" / "symphony-icon.png"

ITERM2_ICON_CACHE_PREFIX = "symphony-tab-icon-"

ITERM2_ICON_CUSTOM = 2

ITERM2_ICON_AUTOMATIC = 1


def terminal_title(title: str = "") -> str:
    clean = " ".join("".join(
        c for c in title if unicodedata.category(c) != "Cc"
    ).split())[:TITLE_MAX_CHARS].rstrip()
    return f"{TITLE_ICON} {clean} · Symphony" if clean else f"{TITLE_ICON} Symphony"


def title_sequence(title: str = "") -> str:
    return f"\x1b]0;{terminal_title(title)}\x07"


SET_TITLE = title_sequence()


def sound_sequence(sound: str, message: str = "Symphony needs attention") -> str:
    if sound == "bell":
        return BELL
    if sound == "osc9":
        return f"\x1b]9;{message}\x07"
    return ""


def iterm2_icon_supported(env: Mapping[str, str] | None = None) -> bool:
    values = os.environ if env is None else env
    if values.get("TMUX") or values.get("STY") or values.get("SSH_CONNECTION"):
        return False
    return values.get("LC_TERMINAL") == "iTerm2" or values.get("TERM_PROGRAM") == "iTerm.app"


def profile_property_sequence(props: Sequence[tuple[str, object]]) -> str:
    parts = []
    for key, value in props:
        payload = base64.b64encode(json.dumps(value).encode("utf-8")).decode("ascii")
        parts.append(f"{key}={payload}")
    return f"\x1b]1337;SetProfileProperty={';'.join(parts)}\x07"


def cached_tab_icon(source: Path = ITERM2_ICON_ASSET) -> Path | None:
    try:
        data = source.read_bytes()
    except OSError:
        return None
    digest = hashlib.sha256(data).hexdigest()[:8]
    cache = symphony_dir() / "cache"
    path = cache / f"{ITERM2_ICON_CACHE_PREFIX}{digest}.png"
    try:
        if path.read_bytes() == data:
            return path
    except OSError:
        pass
    try:
        cache.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        path.chmod(0o600)
        for stale in cache.glob(f"{ITERM2_ICON_CACHE_PREFIX}*.png"):
            if stale != path:
                stale.unlink(missing_ok=True)
    except OSError:
        return None
    return path


class TerminalTitleSurface:

    _iterm2_icon = False

    def on_mount(self) -> None:
        if self._driver is None:
            return
        self._driver.write(PUSH_TITLE + SET_TITLE)
        if iterm2_icon_supported() and (path := cached_tab_icon()) is not None:
            self._driver.write(profile_property_sequence([
                ("Icon", ITERM2_ICON_CUSTOM),
                ("Custom Icon Path", str(path)),
            ]))
            self._iterm2_icon = True

    def on_unmount(self) -> None:
        if self._driver is None:
            return
        if self._iterm2_icon:
            self._driver.write(profile_property_sequence([("Icon", ITERM2_ICON_AUTOMATIC)]))
            self._iterm2_icon = False
        self._driver.write(POP_TITLE)

    def set_terminal_title(self, title: str = "") -> None:
        self._write(title_sequence(title))

    def ring(self, sound: str) -> None:
        sequence = sound_sequence(sound)
        if sequence:
            self._write(sequence)

    def _write(self, data: str) -> None:
        if self._driver is not None:
            self._driver.write(data)
