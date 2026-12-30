from __future__ import annotations

import asyncio

from pydantic import Field

from coding_agent.addons.artifacts.kinds import ArtifactKind
from coding_agent.addons.artifacts.store import ArtifactIndex
from coding_agent.tools.base import NonEmptyPath, ToolArgsModel, WorkspaceTool
from core_harness import CoreHarness


class CreateArgs(ToolArgsModel):
    kind: ArtifactKind = Field(description="Preview type matching the file extension: html, csv, json or image.")
    path: NonEmptyPath = Field(description="Existing entry file under .symphony/artifacts/<name>/")
    title: str = Field("", description="Short display name. Defaults to the previous title or filename.")


class CreateArtifactTool(WorkspaceTool):
    name = "create_artifact"
    description = (
        "Present a verified HTML, CSV, JSON or image file to the user. Read the create-artifact skill "
        "before building. Never create artifact files in the workspace root. Use only "
        ".symphony/artifacts/<name>/ and pass the entry file, e.g. .symphony/artifacts/report/index.html. "
        "Call again with the same path after edits to refresh the preview."
    )
    args_model = CreateArgs
    index: ArtifactIndex | None = None
    owner: CoreHarness | None = None

    async def run(self, kind: ArtifactKind, path: str, title: str = "") -> str:
        if self.owner is None or self.index is None or not self.owner.session_id:
            raise ValueError("session artifact previews are unavailable")
        row, created = await asyncio.to_thread(
            self.index.present, self.owner.session_id, path, ArtifactKind(kind), title
        )
        action = "created" if created else "updated"
        await self.owner.emit(f"artifact_{action}", {**row.to_json(), "path": str(self.workspace / row.source)})
        return f"{action} artifact {row.id}"
