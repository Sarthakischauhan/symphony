"""Terminal window title, icon glyph, and attention sounds for the TUI."""

from __future__ import annotations

import unicodedata

PUSH_TITLE = "\x1b[22;0t"

POP_TITLE = "\x1b[23;0t"

BELL = "\x07"

TITLE_ICON = "♪"

TITLE_MAX_CHARS = 80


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


class TerminalTitleSurface:

    def on_mount(self) -> None:
        if self._driver is not None:
            self._driver.write(PUSH_TITLE + SET_TITLE)

    def on_unmount(self) -> None:
        if self._driver is not None:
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
