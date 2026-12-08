"""The start screen's logo, shared by the Textual welcome card and the server's welcome facts.

Kept free of Textual so ``symphony serve`` can send it to a terminal client.
"""

from __future__ import annotations

import tomllib
from pathlib import Path

LOGO = (
    " ███████╗██╗   ██╗███╗   ███╗██████╗ ██╗  ██╗ ██████╗ ███╗   ██╗██╗   ██╗",
    " ██╔════╝╚██╗ ██╔╝████╗ ████║██╔══██╗██║  ██║██╔═══██╗████╗  ██║╚██╗ ██╔╝",
    " ███████╗ ╚████╔╝ ██╔████╔██║██████╔╝███████║██║   ██║██╔██╗ ██║ ╚████╔╝ ",
    " ╚════██║  ╚██╔╝  ██║╚██╔╝██║██╔═══╝ ██╔══██║██║   ██║██║╚██╗██║  ╚██╔╝  ",
    " ███████║   ██║   ██║ ╚═╝ ██║██║     ██║  ██║╚██████╔╝██║ ╚████║   ██║   ",
    " ╚══════╝   ╚═╝   ╚═╝     ╚═╝╚═╝     ╚═╝  ╚═╝ ╚═════╝ ╚═╝  ╚═══╝   ╚═╝   ",
)
RAINBOW = ("#ff5f5f", "#ffaf5f", "#ffff5f", "#5fff5f", "#5fffff", "#5fafff", "#af5fff")


def load_art(workspace: Path) -> list[str]:
    """``art`` from ``.symphony/dashboard.toml`` or ``dashboard.toml``, else the Symphony logo."""
    for config in (workspace / ".symphony" / "dashboard.toml", workspace / "dashboard.toml"):
        try:
            with config.open("rb") as stream:
                art = tomllib.load(stream).get("art")
        except (OSError, tomllib.TOMLDecodeError):
            continue
        if art is None:
            break
        # An explicit but malformed art setting shows no logo, as before.
        return art if isinstance(art, list) and all(isinstance(line, str) for line in art) else []
    return list(LOGO)


def installed_version() -> str:
    """The installed symphony-code version, or empty in a checkout without metadata."""
    from importlib.metadata import PackageNotFoundError, version

    try:
        return version("symphony-code")
    except PackageNotFoundError:
        return ""


__all__ = ["LOGO", "RAINBOW", "installed_version", "load_art"]
