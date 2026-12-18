from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter
from fastapi.responses import FileResponse, JSONResponse, Response

STATIC_TYPES = {
    ".html": "text/html",
    ".js": "text/javascript",
    ".css": "text/css",
    ".svg": "image/svg+xml",
    ".woff2": "font/woff2",
}


def create_frontend_router(*, static: Path) -> APIRouter:
    router = APIRouter()

    @router.get("/{asset:path}")
    def frontend(asset: str) -> Response:
        if asset.startswith("api/") or asset == "api":
            return JSONResponse({"detail": "Not found"}, status_code=404)
        root = static.resolve()
        path = (root / (asset or "index.html")).resolve()
        if not path.is_relative_to(root) or not path.is_file():
            return JSONResponse({"detail": "Not found"}, status_code=404)
        return FileResponse(path, media_type=STATIC_TYPES.get(path.suffix, "application/octet-stream"))

    return router
