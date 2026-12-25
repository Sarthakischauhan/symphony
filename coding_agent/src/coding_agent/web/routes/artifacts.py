from __future__ import annotations

import mimetypes
import secrets
import uuid

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse, Response

from coding_agent.addons.artifacts.store import ArtifactIndex
from coding_agent.web.backend import CodingAgentBackend
from coding_agent.web.guard import ARTIFACT_ROUTE

ARTIFACT_CSP = (
    "sandbox allow-scripts; default-src 'self' https: data: blob: 'unsafe-inline' 'unsafe-eval'; "
    "connect-src 'none'; form-action 'none'; base-uri 'none'; frame-ancestors {origin}"
)


def create_artifacts_router(
    backend: CodingAgentBackend,
    *,
    origin: str,
    artifact_token: str,
) -> APIRouter:
    router = APIRouter()
    artifacts = ArtifactIndex(backend.store.root, backend.workspace)

    @router.get("/api/sessions/{session_id}/artifacts")
    def session_artifacts(session_id: uuid.UUID) -> dict[str, object]:
        sid = str(session_id)
        return {
            "artifacts": [manifest.to_json() for manifest in artifacts.manifests(sid)],
            "base": f"/{ARTIFACT_ROUTE}/{artifact_token}/{sid}",
        }

    @router.get(f"/{ARTIFACT_ROUTE}/{{capability}}/{{session_id}}/{{artifact_id}}/{{relative:path}}")
    def artifact_file(capability: str, session_id: uuid.UUID, artifact_id: str, relative: str) -> Response:
        if not secrets.compare_digest(capability, artifact_token):
            raise HTTPException(status_code=403, detail="Invalid capability")
        try:
            path = artifacts.file(str(session_id), artifact_id, relative)
        except (KeyError, ValueError, OSError):
            raise HTTPException(status_code=404, detail="Not found") from None
        return FileResponse(
            path,
            media_type=mimetypes.guess_type(path.name)[0] or "application/octet-stream",
            headers={"Content-Security-Policy": ARTIFACT_CSP.format(origin=origin)},
        )

    return router
