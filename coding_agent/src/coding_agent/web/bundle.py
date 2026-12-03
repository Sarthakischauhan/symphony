"""Compatibility for older updaters that import this after replacing the package.

Web assets now ship in the wheel, so no separate download or activation is
needed. Keep this module until releases with the legacy updater are obsolete.
"""

from pathlib import Path


class BundleError(RuntimeError):
    """Legacy exception type retained for older update processes."""


def bundle_root() -> Path:
    """Return the former bundle location without creating or modifying it."""
    from coding_agent.config.paths import symphony_dir

    return symphony_dir() / "web"


def install(version: str, root: Path) -> Path:
    """Satisfy the legacy updater; the wheel already contains the web assets."""
    return root
