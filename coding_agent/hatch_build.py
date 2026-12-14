"""Hatch build hook for symphony-code: package the Symphony Web frontend.

A standard wheel build runs ``npm ci`` and ``npm run build`` in ``web-ui`` and
ships ``web-ui/dist`` as ``coding_agent/web/dist``, so the installed
``symphony web`` serves it with no download. The built frontend is never
committed; an editable install serves the source checkout's ``web-ui/dist``.

With ``SYMPHONY_NATIVE_CLIENT`` naming a directory staged by
``native-tui/scripts/stage-native.mjs``, the wheel also carries the compiled
terminal client as ``coding_agent/native`` and is tagged for one platform,
``SYMPHONY_WHEEL_PLATFORM`` (for example ``manylinux_2_34_x86_64``). Without
it the wheel stays pure Python and ``symphony`` needs a checkout's client.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

from hatchling.builders.hooks.plugin.interface import BuildHookInterface

PACKAGE_PATH = "coding_agent/web/dist"
NATIVE_PATH = "coding_agent/native"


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


def native_build_data(staged: Path, platform: str) -> dict:
    """What a platform wheel adds for the staged native client: its files and its tag. Raises when
    the staging is incomplete or no platform is named, so a broken client is never published."""
    if not platform:
        raise RuntimeError("SYMPHONY_NATIVE_CLIENT needs SYMPHONY_WHEEL_PLATFORM, the wheel's platform tag")
    binary = staged / "symphony-tui"
    if not (binary.is_file() and os.access(binary, os.X_OK)):
        raise RuntimeError(f"no executable symphony-tui in {staged}; run native-tui/scripts/stage-native.mjs")
    if not any(staged.glob("icudt*.dat")):
        raise RuntimeError(f"no ICU data (icudt*.dat) in {staged}; the client cannot start without it")
    if not (staged / "libnode" / "manifest.json").is_file():
        raise RuntimeError(f"no libnode pack in {staged / 'libnode'}; generate_ui cards could not draw")
    return {
        "force_include": {str(staged): NATIVE_PATH},
        "pure_python": False,
        # The client does not link Python, so one wheel serves every Python on the platform.
        "tag": f"py3-none-{platform}",
    }


class CustomBuildHook(BuildHookInterface):
    """Build the frontend into a standard wheel."""

    def initialize(self, version: str, build_data: dict) -> None:
        """For a standard wheel, build the frontend and include it as ``coding_agent/web/dist``."""
        if self.target_name != "wheel" or version != "standard":
            return
        dist = build_frontend(Path(self.root) / "web-ui")
        build_data["force_include"][str(dist)] = PACKAGE_PATH
        staged = os.environ.get("SYMPHONY_NATIVE_CLIENT", "").strip()
        if staged:
            native = native_build_data(Path(staged).resolve(), os.environ.get("SYMPHONY_WHEEL_PLATFORM", "").strip())
            build_data["force_include"].update(native.pop("force_include"))
            build_data.update(native)
