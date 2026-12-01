"""Create a session artifact from content or an existing path."""
import asyncio
import uuid

from pydantic import ConfigDict, Field, model_validator

from coding_agent.addons.artifacts.addon import artifact_frame
from coding_agent.addons.artifacts.capture import snapshot_path
from coding_agent.addons.artifacts.kinds import ArtifactKind
from coding_agent.addons.artifacts.store import artifact_id
from coding_agent.tools.artifacts import ArtifactTool
from coding_agent.tools.base import NonEmptyPath, ToolArgsModel


class CreateArgs(ToolArgsModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=False)
    kind: ArtifactKind = Field(..., description="html, csv, json or image.")
    title: str = Field("", description="Short artifact title; required with content, defaults to the file or folder name with path.")
    content: str | None = Field(None, description="Complete text, or base64 image bytes. Supply exactly one of content or path.")
    path: NonEmptyPath | None = Field(None, description="Existing file, or HTML website folder with index.html. Relative to the working directory. Supply exactly one of path or content.")

    @model_validator(mode="after")
    def check_source(self):
        if (self.content is None) == (self.path is None):
            raise ValueError("provide exactly one of content or path")
        if self.content is not None and not self.title.strip():
            raise ValueError("title is required with content")
        return self


class CreateArtifactTool(ArtifactTool):
    name = "create_artifact"
    description = (
        "Create an artifact in session storage from content or an existing file or website folder. "
        "Supply exactly one of content or path. Images in content use base64. "
        "Files written by tools are captured automatically; use path for other outputs."
    )
    args_model = CreateArgs

    async def run(self, kind: ArtifactKind, title: str = "", content: str | None = None, path: str | None = None) -> str:
        store, owner, session = self.context()
        if path is not None:
            captured = await asyncio.to_thread(snapshot_path, self.resolve_path(path), self.workspace, ArtifactKind(kind), title)
        else:
            assert content is not None
            captured = self.capture(kind, title, content, f"artifact:{uuid.uuid4().hex}")
        saved = await asyncio.to_thread(store.save, session, captured, "")
        if saved is not None:
            event, body = artifact_frame(store, session, saved)
            await owner.emit(event, body)
        action = "unchanged" if saved is None else "created" if saved.created else "updated"
        return f"{action} artifact {artifact_id(captured.kind, captured.source)}"
