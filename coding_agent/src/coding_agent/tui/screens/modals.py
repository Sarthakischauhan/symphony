"""Lazy compatibility facade for modal screens split into focused modules."""

from __future__ import annotations

from importlib import import_module

_EXPORTS = {
    "ContextModal": "coding_agent.tui.screens.context",
    "CostBreakdownScreen": "coding_agent.tui.screens.usage",
    "ExtensionsModal": "coding_agent.tui.screens.extensions",
    "LearningCard": "coding_agent.tui.screens.learning",
    "LearningModal": "coding_agent.tui.screens.learning",
    "SAMPLE_CODE": "coding_agent.tui.screens.theme_picker",
    "ThemeEntry": "coding_agent.tui.screens.theme_picker",
    "ThemePickerScreen": "coding_agent.tui.screens.theme_picker",
    "UsageScreen": "coding_agent.tui.screens.usage",
    "configured_provider_ids": "coding_agent.tui.screens.usage",
    "quota_service": "coding_agent.tui.screens.usage",
}
__all__ = sorted(_EXPORTS)


def __getattr__(name: str) -> object:
    if name not in _EXPORTS:
        raise AttributeError(f"module 'coding_agent.tui.screens.modals' has no attribute {name!r}")
    value = globals()[name] = import_module(_EXPORTS[name]).__dict__[name]
    return value
