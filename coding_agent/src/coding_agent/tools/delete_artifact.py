"""Delete a session artifact."""
import asyncio

from pydantic import Field

from coding_agent.tools.artifacts import ArtifactTool
from coding_agent.tools.base import ToolArgsModel


class DeleteArgs(ToolArgsModel):
    artifact_id: str = Field(..., description="ID of an artifact in this session, as returned by create_artifact.")


class DeleteArtifactTool(ArtifactTool):
    name = "delete_artifact"
    description = (
        "Permanently delete a session artifact and all of its versions. Use it only "
        "when the user asks, or to remove an artifact you published by mistake. It "
        "does not touch workspace files; a file captured as an artifact stays on disk."
    )
    args_model = DeleteArgs

    async def run(self, artifact_id: str) -> str:
        store, owner, session = self.context()
        await asyncio.to_thread(store.delete, session, artifact_id)
        await owner.emit("artifact_deleted", {"id": artifact_id})
        return f"deleted artifact {artifact_id}"
