"""Write a text file in the workspace."""

from __future__ import annotations


from pydantic import ConfigDict, Field

from coding_agent.tools.base import NonEmptyPath, ToolArgsModel, WorkspaceTool


class WriteFileArgs(ToolArgsModel):
    """File content is whitespace-significant; only the path is normalized."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=False)

    path: NonEmptyPath = Field(
        ...,
        min_length=1,
        description=(
            "File to create or overwrite, e.g. 'src/app/config.py'. Relative paths start "
            "at the working directory; absolute and ~ paths are allowed."
        ),
    )
    content: str = Field(..., description=(
        "The complete new file contents as UTF-8 text, written byte for byte. Include "
        "every line, the exact indentation, and a trailing newline if the file should "
        "end with one. Never use placeholders such as '... rest unchanged'."
    ))


class WriteFileTool(WorkspaceTool):
    name = "write_file"
    description = (
        "Create a new file, or replace an existing file's entire contents. Use it for "
        "new files and for rewrites where most of the file changes. To change part of "
        "an existing file, use patch instead: it is safer and costs far fewer tokens. "
        "This overwrites without merging, so read an existing file first and keep "
        "anything you did not mean to change. Content is written exactly as given, "
        "including indentation and the final newline. Missing parent directories are "
        "created. Returns the path and the number of bytes written. Do not create files "
        "with bash redirection or heredocs. Relative paths start at the working "
        "directory; absolute and ~ paths are allowed."
    )
    args_model = WriteFileArgs

    def run(self, path: str, content: str) -> str:
        try:
            target = self.resolve_path(path)
            target.parent.mkdir(parents=True, exist_ok=True)
            encoded = content.encode("utf-8")
            target.write_bytes(encoded)
        except (TypeError, ValueError, OSError) as exc:
            return f"error: failed to write {path}: {exc}"
        return f"wrote {path} ({len(encoded)} bytes)"
