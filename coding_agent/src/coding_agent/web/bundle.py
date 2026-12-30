"""Compatibility for older updaters that import this after replacing the package.

Web assets now ship in the wheel, so no separate download or activation is
needed. Keep this module until releases with the legacy updater are obsolete.
"""

from pathlib import Path


class BundleError(RuntimeError):
    pass


def bundle_root() -> Path:
    from coding_agent.config.paths import symphony_dir

    return symphony_dir() / "web"


def install(version: str, root: Path) -> Path:
    return root
