from __future__ import annotations

from enum import Enum


class CodingAgentEventType(str, Enum):
    APPROVAL_REQUIRED = "approval_required"
    APPROVAL_RESOLVED = "approval_resolved"
    ARTIFACT_CREATED = "artifact_created"
    ARTIFACT_UPDATED = "artifact_updated"
    ARTIFACT_DELETED = "artifact_deleted"
    MCP_SUBSCRIPTION = "mcp_subscription"
