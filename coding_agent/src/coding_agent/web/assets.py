"""Find the built Symphony Web frontend to serve.

A ``symphony-code`` wheel carries the frontend as package data in
``coding_agent/web/dist``: its build hook (``coding_agent/hatch_build.py``)
runs ``npm ci`` and ``npm run build`` in ``web-ui`` when the wheel is built. A
source checkout serves ``web-ui/dist`` instead, building it with npm first if
it is missing.
"""

from __future__ import annotations

import contextlib
import hashlib
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

try:
    import fcntl
except ImportError:
    fcntl = None

PACKAGED = Path(__file__).resolve().with_name("dist")
# A source checkout keeps the frontend next to the Python package.
SOURCE = Path(__file__).resolve().parents[3] / "web-ui"


class AssetsError(RuntimeError):
    """No built frontend could be found or built."""


@contextlib.contextmanager
def _build_lock(source: Path):
    if fcntl is None:
        yield
        return
    digest = hashlib.sha256(str(source.resolve()).encode("utf-8")).hexdigest()[:12]
    lock_path = Path(tempfile.gettempdir()) / f"symphony-web-build-{digest}.lock"
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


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
        with _build_lock(source):
            if (dist / "index.html").is_file():
                return dist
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
