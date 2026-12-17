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
    kind: ArtifactKind = Field(..., description=(
        "html: a page or website. csv: a table. json: structured data. image: png, jpeg, "
        "webp, gif, or svg. It decides how hosts preview the artifact."))
    title: str = Field("", description=(
        "Short human-readable title, e.g. 'Q3 latency report'. Required with content; "
        "with path it defaults to the file or folder name."))
    content: str | None = Field(None, description=(
        "The complete artifact: text for html, csv, and json; base64-encoded bytes for "
        "image. Supply exactly one of content or path."))
    path: NonEmptyPath | None = Field(None, description=(
        "An existing file, or a website folder containing index.html, to publish. "
        "Relative to the working directory. Supply exactly one of path or content."))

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
        "Publish an html page or website, csv table, json document, or image as a "
        "session artifact the user can open and preview. Files you write with "
        "write_file, patch, or generate_image are captured automatically, so do not "
        "call this for them. Use path to publish a file or website folder made another "
        "way, such as a command's output. Use content to publish something without "
        "creating a file in the workspace; title is then required. Supply exactly one "
        "of content or path. Content is stored in session storage, not the workspace, "
        "and is limited to 20 MiB. Returns the new artifact id; pass it to "
        "update_artifact or delete_artifact."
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
