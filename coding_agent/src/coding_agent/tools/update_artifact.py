"""Replace a session artifact's content."""
import asyncio
from dataclasses import replace

from pydantic import ConfigDict, Field

from coding_agent.addons.artifacts.addon import artifact_frame
from coding_agent.tools.artifacts import ArtifactTool
from coding_agent.tools.base import ToolArgsModel


class UpdateArgs(ToolArgsModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=False)
    artifact_id: str = Field(..., description="ID of an artifact in this session, as returned by create_artifact.")
    content: str | None = Field(None, description=(
        "The complete new content, not a diff: text for html, csv, and json, or "
        "base64-encoded bytes for an image. Omit it to change only the title."))
    title: str | None = Field(None, description="New title. Omit it to keep the current title.")


class UpdateArtifactTool(ArtifactTool):
    name = "update_artifact"
    description = (
        "Store a new version of an existing session artifact, replacing its content, "
        "its title, or both. Use it to revise an artifact you published with content. "
        "For an artifact captured from a workspace file, edit the file instead; the new "
        "version is captured automatically. The kind cannot change. Identical content "
        "and title store nothing and report the artifact unchanged."
    )
    args_model = UpdateArgs

    async def run(self, artifact_id: str, content: str | None = None, title: str | None = None) -> str:
        store, owner, session = self.context()
        previous = await asyncio.to_thread(store.get, session, artifact_id)
        if content is None:
            def existing():
                from coding_agent.addons.artifacts.capture import Snapshot
                folder = store.folder(session, artifact_id) / f"v{previous.version}"
                files = tuple((name, (folder / name).read_bytes()) for name in store.files(session, previous))
                entry = previous.entry.split("/", 1)[1]
                return Snapshot(previous.kind, previous.source, previous.title, entry, previous.mime, files)
            captured = replace(await asyncio.to_thread(existing), title=title if title is not None else previous.title)
        else:
            captured = self.capture(previous.kind, title if title is not None else previous.title, content, previous.source)
        saved = await asyncio.to_thread(store.save, session, captured, "")
        if saved:
            event, body = artifact_frame(store, session, saved)
            await owner.emit(event, body)
        return f"updated artifact {artifact_id}" if saved else f"artifact {artifact_id} unchanged"
