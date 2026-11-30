"""The ``.env`` files Symphony's commands load at start.

Provider modules used to call ``load_dotenv(override=True)`` at import.
python-dotenv then searched upward from the provider module's folder, so a
checkout loaded ``core_ai/.env`` (the file ``generate_models.py`` reads) and
an installed package loaded nothing. Importing a provider no longer reads any
file; each command loads the same file itself, before it does any work.
"""

from __future__ import annotations

import os
from pathlib import Path

ENV_FILE = ".env"
# The folder the provider modules live in; the search started there.
PROVIDERS_DIR = Path(__file__).resolve().parent / "providers"


def checkout_env_file() -> Path | None:
    """The nearest ``.env`` at or above the provider modules, as python-dotenv found it."""
    for folder in (PROVIDERS_DIR, *PROVIDERS_DIR.parents):
        candidate = folder / ENV_FILE
        if candidate.is_file():
            return candidate
    return None


def symphony_env_file() -> Path:
    """``.env`` in the Symphony home (``SYMPHONY_HOME``, else ``~/.symphony``)."""
    override = os.environ.get("SYMPHONY_HOME", "").strip()
    home = Path(override) if override else Path.home() / ".symphony"
    return home.expanduser() / ENV_FILE


def load_checkout_env() -> Path | None:
    """Load the checkout ``.env`` over the process env, as importing a provider used to. Returns the file loaded."""
    path = checkout_env_file()
    if path is not None:
        from dotenv import load_dotenv

        load_dotenv(path, override=True)
    return path
