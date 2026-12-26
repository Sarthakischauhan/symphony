from __future__ import annotations

import importlib
import shutil
import subprocess
import sys
from pathlib import Path

from coding_agent.config.paths import symphony_dir

VERSION = "1.63.0"


def runtime_dir() -> Path:
    return symphony_dir() / "runtimes" / f"playwright-{VERSION}-{sys.implementation.cache_tag}"


def load_driver() -> None:
    target = runtime_dir()
    if target.is_dir() and str(target) not in sys.path:
        sys.path.append(str(target))
        importlib.invalidate_caches()
    try:
        import playwright.sync_api  # noqa: F401
    except ImportError as exc:
        raise RuntimeError("Browser support requires Playwright. With approval run 'symphony browser install', then retry.") from exc


def setup_browser(install: bool) -> None:
    if install:
        uv = shutil.which("uv")
        if not uv:
            raise SystemExit("Browser setup needs uv. Install uv or use symphony-code[browser] in a Python environment.")
        subprocess.run([uv, "pip", "install", "--no-config", "--only-binary", ":all:", "--target", str(runtime_dir()),
                        "--python-version", f"{sys.version_info.major}.{sys.version_info.minor}",
                        f"playwright=={VERSION}"], check=True)
    try:
        load_driver()
    except RuntimeError as exc:
        raise SystemExit(str(exc)) from exc
    from playwright.sync_api import sync_playwright

    with sync_playwright() as driver:
        print(f"Playwright driver ready ({driver.chromium.name})")
