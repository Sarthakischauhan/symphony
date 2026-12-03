"""Find the built Symphony Web frontend to serve.

A ``symphony-code`` wheel carries the frontend as package data in
``coding_agent/web/dist``: its build hook (``coding_agent/hatch_build.py``)
runs ``npm ci`` and ``npm run build`` in ``web-ui`` when the wheel is built. A
source checkout serves ``web-ui/dist`` instead, building it with npm first if
it is missing.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

PACKAGED = Path(__file__).resolve().with_name("dist")
# A source checkout keeps the frontend next to the Python package.
SOURCE = Path(__file__).resolve().parents[3] / "web-ui"


class AssetsError(RuntimeError):
    """No built frontend could be found or built."""


def resolve_static(packaged: Path = PACKAGED, source: Path = SOURCE) -> Path:
    """The directory to serve: the wheel's frontend, else the source checkout's build."""
    if (packaged / "index.html").is_file():
        return packaged
    if (source / "package.json").is_file():
        dist = source / "dist"
        if (dist / "index.html").is_file():
            return dist
        npm = shutil.which("npm")
        if npm is None:
            raise AssetsError(f"{source} needs npm to build the Symphony Web frontend")
        steps = ([] if (source / "node_modules").is_dir() else [[npm, "ci"]]) + [[npm, "run", "build"]]
        for step in steps:
            built = subprocess.run(step, cwd=source, check=False, text=True, capture_output=True)
            if built.returncode != 0:
                detail = "\n".join(part.strip() for part in (built.stdout, built.stderr) if part.strip())
                raise AssetsError(f"`{' '.join(step[1:])}` failed in {source}" + (f":\n{detail}" if detail else ""))
        if (dist / "index.html").is_file():
            return dist
    raise AssetsError(
        f"This symphony-code install has no Symphony Web frontend ({packaged} is missing); "
        "reinstall symphony-code from a release wheel"
    )


__all__ = ["AssetsError", "PACKAGED", "SOURCE", "resolve_static"]
