"""Create a session artifact without a workspace file."""
import asyncio
import uuid

from pydantic import ConfigDict, Field
from coding_agent.addons.artifacts.addon import artifact_frame
from coding_agent.addons.artifacts.kinds import ArtifactKind
from coding_agent.tools.artifacts import ArtifactTool
from coding_agent.tools.base import ToolArgsModel


class CreateArgs(ToolArgsModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=False)
    kind: ArtifactKind = Field(..., description="html, csv, json or image.")
    title: str = Field(..., min_length=1, description="Short artifact title.")
    content: str = Field(..., description="Complete text content, or base64-encoded image bytes.")


class CreateArtifactTool(ArtifactTool):
    name = "create_artifact"
    description = "Create an artifact directly in session storage without writing a workspace file. Images use base64 content."
    args_model = CreateArgs

    async def run(self, kind: ArtifactKind, title: str, content: str) -> str:
        store, owner, session = self.context()
        captured = self.capture(kind, title, content, f"artifact:{uuid.uuid4().hex}")
        saved = await asyncio.to_thread(store.save, session, captured, "")
        assert saved is not None
        event, body = artifact_frame(store, session, saved)
        await owner.emit(event, body)
        return f"created artifact {saved.manifest.id}"
