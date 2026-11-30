"""Realtime Grok voice as a harness add-on.

Exports load on first use, so the composer can read voice credentials without
loading the harness addon.
"""

from __future__ import annotations

from coding_agent._lazy import resolve

# typing costs ~10 ms to import; type checkers treat a module-level
# TYPE_CHECKING = False the same as typing's.
TYPE_CHECKING = False
if TYPE_CHECKING:
    from typing import Any

    from coding_agent.addons.voice.addon import VoiceAddon

_EXPORTS = {
    "VoiceAddon": ("coding_agent.addons.voice.addon", "VoiceAddon"),
}

__all__ = ["VoiceAddon"]


def __getattr__(name: str) -> Any:
    return resolve(globals(), name, _EXPORTS)
