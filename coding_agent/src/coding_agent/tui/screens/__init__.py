"""TUI screens: modal host plus resume, history, file selector, and inspectors.

Each screen module loads on first use, so importing one screen (or the modal
base) does not import every other screen.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from coding_agent._lazy import resolve

if TYPE_CHECKING:
    from coding_agent.tui.screens.context import ContextModal
    from coding_agent.tui.screens.diff import DiffFileCard, DiffModal
    from coding_agent.tui.screens.extensions import ExtensionsModal
    from coding_agent.tui.screens.file_selector import (
        FileOption,
        WorkspaceFileIndex,
        active_file_mention,
        complete_file_mention,
        file_matches,
    )
    from coding_agent.tui.screens.history import load_session_history
    from coding_agent.tui.screens.learning import LearningCard, LearningModal
    from coding_agent.tui.screens.langfuse import LangfuseSetupScreen
    from coding_agent.tui.screens.modal import (
        ContentModal,
        EmptyState,
        ModalBase,
        ModalCloseButton,
        ModalScroll,
    )
    from coding_agent.tui.screens.onboard import OnboardApp, ProviderOnboardScreen, ProviderWizard
    from coding_agent.tui.screens.resume import ResumeApp, SessionOption, load_session_options
    from coding_agent.tui.tools.images import ImageModal

_EXPORTS = {
    "ContentModal": ("coding_agent.tui.screens.modal", "ContentModal"),
    "ContextModal": ("coding_agent.tui.screens.context", "ContextModal"),
    "DiffFileCard": ("coding_agent.tui.screens.diff", "DiffFileCard"),
    "DiffModal": ("coding_agent.tui.screens.diff", "DiffModal"),
    "ExtensionsModal": ("coding_agent.tui.screens.extensions", "ExtensionsModal"),
    "EmptyState": ("coding_agent.tui.screens.modal", "EmptyState"),
    "FileOption": ("coding_agent.tui.screens.file_selector", "FileOption"),
    "WorkspaceFileIndex": ("coding_agent.tui.screens.file_selector", "WorkspaceFileIndex"),
    "ImageModal": ("coding_agent.tui.tools.images", "ImageModal"),
    "LearningCard": ("coding_agent.tui.screens.learning", "LearningCard"),
    "LearningModal": ("coding_agent.tui.screens.learning", "LearningModal"),
    "LangfuseSetupScreen": ("coding_agent.tui.screens.langfuse", "LangfuseSetupScreen"),
    "ModalBase": ("coding_agent.tui.screens.modal", "ModalBase"),
    "ModalCloseButton": ("coding_agent.tui.screens.modal", "ModalCloseButton"),
    "ModalScroll": ("coding_agent.tui.screens.modal", "ModalScroll"),
    "OnboardApp": ("coding_agent.tui.screens.onboard", "OnboardApp"),
    "ProviderOnboardScreen": ("coding_agent.tui.screens.onboard", "ProviderOnboardScreen"),
    "ProviderWizard": ("coding_agent.tui.screens.onboard", "ProviderWizard"),
    "ResumeApp": ("coding_agent.tui.screens.resume", "ResumeApp"),
    "SessionOption": ("coding_agent.tui.screens.resume", "SessionOption"),
    "active_file_mention": ("coding_agent.tui.screens.file_selector", "active_file_mention"),
    "complete_file_mention": ("coding_agent.tui.screens.file_selector", "complete_file_mention"),
    "file_matches": ("coding_agent.tui.screens.file_selector", "file_matches"),
    "load_session_history": ("coding_agent.tui.screens.history", "load_session_history"),
    "load_session_options": ("coding_agent.tui.screens.resume", "load_session_options"),
}

__all__ = [
    "ContentModal",
    "ContextModal",
    "DiffFileCard",
    "DiffModal",
    "ExtensionsModal",
    "EmptyState",
    "FileOption",
    "WorkspaceFileIndex",
    "ImageModal",
    "LearningCard",
    "LearningModal",
    "LangfuseSetupScreen",
    "ModalBase",
    "ModalCloseButton",
    "ModalScroll",
    "OnboardApp",
    "ProviderOnboardScreen",
    "ProviderWizard",
    "ResumeApp",
    "SessionOption",
    "active_file_mention",
    "complete_file_mention",
    "file_matches",
    "load_session_history",
    "load_session_options",
]


def __getattr__(name: str) -> Any:
    return resolve(globals(), name, _EXPORTS)
