from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter

from coding_agent.web.backend import CodingAgentBackend
from coding_agent.web.routes.artifacts import ARTIFACT_CSP, create_artifacts_router
from coding_agent.web.routes.frontend import STATIC_TYPES, create_frontend_router
from coding_agent.web.routes.sessions import (
    IMAGE_TYPES,
    Attachment,
    ForkSession,
    ImageRun,
    OpenedSession,
    OpenSession,
    create_sessions_router,
    stage_attachments,
)
from coding_agent.web.routes.workspace import create_workspace_router
from core_server import ServerConfig


def create_web_router(
    backend: CodingAgentBackend,
    config: ServerConfig,
    *,
    static: Path,
    uploads: Path,
    origin: str,
    artifact_token: str,
) -> APIRouter:
    router = APIRouter()
    router.include_router(create_sessions_router(backend, config, uploads=uploads))
    router.include_router(create_workspace_router(backend))
    router.include_router(create_artifacts_router(backend, origin=origin, artifact_token=artifact_token))
    router.include_router(create_frontend_router(static=static))
    return router


__all__ = [
    "ARTIFACT_CSP",
    "Attachment",
    "ForkSession",
    "IMAGE_TYPES",
    "ImageRun",
    "OpenSession",
    "OpenedSession",
    "STATIC_TYPES",
    "create_web_router",
    "stage_attachments",
]
