"""Where user addons live and which names they may not take.

``<symphony home>/addons/<name>/`` is scanned (``SYMPHONY_HOME`` overrides the
home), and so is the addon directory of every enabled plugin. There is
no project-local addon folder.
"""

from __future__ import annotations

import pkgutil
from pathlib import Path
from typing import Collection, Iterable, Mapping

from core_harness.events import Emit

import coding_agent.addons as builtin_addons
from coding_agent.config.paths import symphony_dir
from core_harness import ExtensionSnapshot, load_addons

BUILTIN_ADDON_NAMES: frozenset[str] = frozenset(
    module.name for module in pkgutil.iter_modules(builtin_addons.__path__)
)


def user_addons_root() -> Path:
    return symphony_dir() / "addons"


def load_user_addons(reserved_names: Collection[str] = (), plugin_roots: Iterable[Path] = (),
                     publishers: Mapping[Path, tuple[str, Emit]] | None = None) -> ExtensionSnapshot:
    """Load ``~/.symphony/addons`` and ``plugin_roots``, the addon directories of enabled plugins.

    The plugins package decides which roots are enabled; this loader runs whatever it is given.
    """
    return load_addons(
        (user_addons_root(), *plugin_roots),
        publishers=publishers,
        reserved_names=BUILTIN_ADDON_NAMES | frozenset(reserved_names),
    )


__all__ = ["BUILTIN_ADDON_NAMES", "load_user_addons", "user_addons_root"]
