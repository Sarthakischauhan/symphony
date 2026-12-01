"""Delete a session artifact."""
import asyncio

from pydantic import Field
from coding_agent.tools.artifacts import ArtifactTool
from coding_agent.tools.base import ToolArgsModel


class DeleteArgs(ToolArgsModel):
    artifact_id: str = Field(..., description="ID of an artifact in this session.")


class DeleteArtifactTool(ArtifactTool):
    name = "delete_artifact"
    description = "Delete an artifact and its versions from this session."
    args_model = DeleteArgs

    async def run(self, artifact_id: str) -> str:
        store, owner, session = self.context()
        await asyncio.to_thread(store.delete, session, artifact_id)
        await owner.emit("artifact_deleted", {"id": artifact_id})
        return f"deleted artifact {artifact_id}"
