from __future__ import annotations

import re
import uuid
from dataclasses import dataclass
from itertools import pairwise
from typing import Literal

from coding_agent.sandbox.executor import Executor

MAX_DIFF_BYTES = 4 * 1024 * 1024
DIFF_TIMEOUT_SECONDS = 60
PATCH_START = re.compile(rb"^diff --git ", re.MULTILINE)
COMMIT = re.compile(r"[0-9a-f]{40,64}")
DIFF = (
    "git -c core.quotepath=off -c diff.noprefix=false -c diff.mnemonicPrefix=false diff --cached --relative "
    "--no-color --no-ext-diff --no-textconv --no-renames --submodule=short"
)
SCRIPT = """
set -e
scratch=$(mktemp -d)
trap 'rm -rf "$scratch"' EXIT
mkdir "$scratch/objects"
index=$(git rev-parse --git-path index)
test ! -f "$index" || cp "$index" "$scratch/index"
GIT_ALTERNATE_OBJECT_DIRECTORIES=$(cd "$(git rev-parse --git-path objects)" && pwd)
GIT_OBJECT_DIRECTORY=$scratch/objects
GIT_INDEX_FILE=$scratch/index
export GIT_ALTERNATE_OBJECT_DIRECTORIES GIT_OBJECT_DIRECTORY GIT_INDEX_FILE
git add -A -- .
{diff} --patch {base}
printf '\\000{marker}\\000'
{diff} --raw -z --no-abbrev {base}
printf '\\000{marker}\\000'
{diff} --numstat -z {base}
"""


class ChangesError(RuntimeError):
    pass


@dataclass(frozen=True)
class FileChange:
    path: str
    status: Literal["A", "M", "D"]
    added: int
    removed: int
    patch: str
    mode: str
    old_mode: str

    def to_json(self) -> dict[str, object]:
        return {
            "path": self.path,
            "status": self.status,
            "added": self.added,
            "removed": self.removed,
            "patch": self.patch,
        }


@dataclass(frozen=True)
class SessionDiff:
    base: str
    files: tuple[FileChange, ...]

    @property
    def added(self) -> int:
        return sum(item.added for item in self.files)

    @property
    def removed(self) -> int:
        return sum(item.removed for item in self.files)

    def to_json(self) -> dict[str, object]:
        return {
            "base": self.base,
            "files": [item.to_json() for item in self.files],
            "added": self.added,
            "removed": self.removed,
        }


async def head_commit(executor: Executor) -> str:
    result = await executor.run("git rev-parse --verify HEAD 2>/dev/null", executor.workspace, 10)
    commit = result.output.decode("ascii", errors="replace").strip()
    return commit if result.exit_code == 0 and COMMIT.fullmatch(commit) else ""


async def current_branch(executor: Executor) -> str:
    result = await executor.run("git branch --show-current 2>/dev/null", executor.workspace, 10)
    return result.output.decode("utf-8", errors="replace").strip() if result.exit_code == 0 else ""


async def session_diff(executor: Executor, base: str, *, max_bytes: int = MAX_DIFF_BYTES) -> SessionDiff:
    if not COMMIT.fullmatch(base):
        raise ChangesError("This session has no recorded starting commit")
    marker = uuid.uuid4().hex
    script = SCRIPT.format(diff=DIFF, base=base, marker=marker)
    result = await executor.run(
        f"({script}) 2>/dev/null", executor.workspace, DIFF_TIMEOUT_SECONDS, max_output_bytes=max_bytes
    )
    if result.timed_out:
        raise ChangesError("Comparing the session's files took too long")
    sections = result.output.rsplit(f"\0{marker}\0".encode(), 2)
    if result.exit_code != 0 or len(sections) != 3:
        raise ChangesError("Could not compare the session's files with its starting commit")
    patches, raw, numstat = sections
    return SessionDiff(base, _files(patches, raw, numstat, truncated=result.truncated))


def _files(patches: bytes, raw: bytes, numstat: bytes, *, truncated: bool) -> tuple[FileChange, ...]:
    counts: dict[str, tuple[int, int]] = {}
    for record in filter(None, numstat.split(b"\0")):
        added, removed, path = record.split(b"\t", 2)
        previous = counts.get(_text(path), (0, 0))
        counts[_text(path)] = (previous[0] + _count(added), previous[1] + _count(removed))
    starts = [match.start() for match in PATCH_START.finditer(patches)]
    chunks = [patches[start:end] for start, end in pairwise([*starts, len(patches)])]
    if truncated and starts and starts[0] == 0:
        chunks = chunks[1:]
    fields = raw.split(b"\0")
    files: list[FileChange] = []
    for header, path in reversed(list(zip(fields[0:-1:2], fields[1::2], strict=True))):
        old_mode, mode, _, _, status = header.decode("ascii").lstrip(":").split(" ")
        size = 2 if status == "T" else 1
        patch = b"".join(chunks[-size:]) if len(chunks) >= size else b""
        del chunks[-size:]
        added, removed = counts.get(_text(path), (0, 0))
        files.append(
            FileChange(_text(path), status if status in ("A", "D") else "M", added, removed, _text(patch), mode, old_mode)
        )
    return tuple(reversed(files))


def _text(value: bytes) -> str:
    return value.decode("utf-8", errors="replace")


def _count(value: bytes) -> int:
    return int(value) if value.isdigit() else 0
