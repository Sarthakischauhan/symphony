"""Open a URL in the user's browser without letting the opener write to this terminal.

``webbrowser.open`` starts ``open``/``osascript``/``xdg-open`` with the caller's
stdio. Inside a full-screen TUI whatever they print to stderr lands on the screen.
Here the opener is started directly with every stdio stream on ``/dev/null``.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
import webbrowser
from urllib.parse import urlparse

_SCHEMES = frozenset({"http", "https", "file"})


def open_url(url: str) -> bool:
    """Ask the desktop to open ``url``. False if it is not a web/file URL or no opener started."""
    if urlparse(url).scheme not in _SCHEMES:
        return False
    opener = shutil.which(_opener_name())
    if opener is None:
        # Windows, or a desktop without a known opener: the stdlib picks one.
        return webbrowser.open(url)
    try:
        subprocess.Popen(
            [opener, url],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except OSError:
        return False
    return True


def _opener_name() -> str:
    if sys.platform == "darwin":
        return "open"
    if sys.platform.startswith("linux"):
        return "xdg-open"
    return ""


__all__ = ["open_url"]
