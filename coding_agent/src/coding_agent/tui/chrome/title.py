from __future__ import annotations

PUSH_TITLE = "\x1b[22;0t"

SET_TITLE = "\x1b]0;Symphony\x07"

POP_TITLE = "\x1b[23;0t"


class TerminalTitleSurface:
    def on_mount(self) -> None:
        if self._driver is not None:
            self._driver.write(PUSH_TITLE + SET_TITLE)

    def on_unmount(self) -> None:
        if self._driver is not None:
            self._driver.write(POP_TITLE)
