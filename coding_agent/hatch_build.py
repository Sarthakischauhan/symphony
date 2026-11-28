"""Hatch build hook for symphony-code: package the Symphony Web frontend.

A standard wheel build runs ``npm ci`` and ``npm run build`` in ``web-ui`` and
ships ``web-ui/dist`` as ``coding_agent/web/dist``, so the installed
``symphony web`` serves it with no download. The built frontend is never
committed; an editable install serves the source checkout's ``web-ui/dist``.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

from hatchling.builders.hooks.plugin.interface import BuildHookInterface

PACKAGE_PATH = "coding_agent/web/dist"


def build_frontend(web_ui: Path) -> Path:
    """Install the locked npm dependencies and build; return the built dist. Raises on any failure."""
    npm = shutil.which("npm")
    if npm is None:
        raise RuntimeError("building the symphony-code wheel needs npm (Node.js) to build the Symphony Web frontend")
    for step in ([npm, "ci"], [npm, "run", "build"]):
        subprocess.run(step, cwd=web_ui, check=True)
    dist = web_ui / "dist"
    if not (dist / "index.html").is_file():
        raise RuntimeError(f"`npm run build` left no index.html in {dist}")
    return dist


class CustomBuildHook(BuildHookInterface):
    """Build the frontend into a standard wheel."""

    def initialize(self, version: str, build_data: dict) -> None:
        """For a standard wheel, build the frontend and include it as ``coding_agent/web/dist``."""
        if self.target_name != "wheel" or version != "standard":
            return
        dist = build_frontend(Path(self.root) / "web-ui")
        build_data["force_include"][str(dist)] = PACKAGE_PATH
