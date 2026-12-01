"""Product harness add-ons.

Feature packages keep each add-on's hooks and supporting machinery together.
This package exports the add-ons that ``CodingAgent`` mounts; each loads on first
use, so importing one add-on module (persistence, learning) does not import them all.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from coding_agent._lazy import resolve

if TYPE_CHECKING:
    from coding_agent.addons.approvals import ApprovalAddon, ApprovalPolicy
    from coding_agent.addons.compaction.addon import AiCompactionAddon, ai_compaction_from_config
    from coding_agent.addons.learning.addon import (
        LEARNING_IDLE_DELAY_SECONDS,
        LearningAddon,
        SessionMemoryAddon,
        inject_memory,
        strip_memory_context,
    )

_EXPORTS = {
    "ApprovalAddon": ("coding_agent.addons.approvals", "ApprovalAddon"),
    "ApprovalPolicy": ("coding_agent.addons.approvals", "ApprovalPolicy"),
    "AiCompactionAddon": ("coding_agent.addons.compaction.addon", "AiCompactionAddon"),
    "ai_compaction_from_config": ("coding_agent.addons.compaction.addon", "ai_compaction_from_config"),
    "LEARNING_IDLE_DELAY_SECONDS": ("coding_agent.addons.learning.addon", "LEARNING_IDLE_DELAY_SECONDS"),
    "LearningAddon": ("coding_agent.addons.learning.addon", "LearningAddon"),
    "SessionMemoryAddon": ("coding_agent.addons.learning.addon", "SessionMemoryAddon"),
    "inject_memory": ("coding_agent.addons.learning.addon", "inject_memory"),
    "strip_memory_context": ("coding_agent.addons.learning.addon", "strip_memory_context"),
}

__all__ = [
    "AiCompactionAddon",
    "ApprovalAddon",
    "ApprovalPolicy",
    "LEARNING_IDLE_DELAY_SECONDS",
    "LearningAddon",
    "SessionMemoryAddon",
    "ai_compaction_from_config",
    "inject_memory",
    "strip_memory_context",
]


def __getattr__(name: str) -> Any:
    return resolve(globals(), name, _EXPORTS)
