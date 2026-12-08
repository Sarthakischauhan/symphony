
from __future__ import annotations

import os
from pathlib import Path

ENV_FILE = ".env"
PROVIDERS_DIR = Path(__file__).resolve().parent / "providers"


def checkout_env_file() -> Path | None:
    for folder in (PROVIDERS_DIR, *PROVIDERS_DIR.parents):
        candidate = folder / ENV_FILE
        if candidate.is_file():
            return candidate
    return None


def symphony_env_file() -> Path:
    override = os.environ.get("SYMPHONY_HOME", "").strip()
    home = Path(override) if override else Path.home() / ".symphony"
    return home.expanduser() / ENV_FILE


def load_checkout_env() -> Path | None:
    path = checkout_env_file()
    if path is not None:
        from dotenv import load_dotenv

        load_dotenv(path, override=True)
    return path
