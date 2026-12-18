"""Unified search for file names and text content."""

from __future__ import annotations

import fnmatch
import re
import shutil
import subprocess
from pathlib import Path
from typing import Optional, TypedDict

from pydantic import Field

from coding_agent.config.config import SearchConfig
from coding_agent.tools.base import ToolArgsModel, WorkspaceTool
from coding_agent.tools.gitignore import DEFAULT_SKIP_DIRS, is_ignored
from core_harness import current_tool_call_id


def _display_path(path: Path, base: Path) -> str:
    try:
        return path.relative_to(base).as_posix()
    except ValueError:
        return str(path)


DEFAULT_SEARCH_CONFIG = SearchConfig()


def find_rg() -> Optional[str]:
    """Path to ripgrep, or ``None`` so search falls back to the Python walker."""
    return shutil.which("rg")


class RgUnavailable(Exception):
    """ripgrep could not run this query; use the Python walker instead."""


class SearchArgs(ToolArgsModel):
    query: str = Field(..., min_length=1, description=(
        "What to match. In content mode it is matched against each line of each file; "
        "in files mode against each file's relative path. Literal text unless regex is "
        "true, e.g. 'def resolve_path' or, with regex, 'class \\w+Tool\\b'."
    ))
    mode: str = Field(default="content", json_schema_extra={"enum": ["content", "files"]}, description=(
        "content (default): return matching lines as path:line:text. files: return "
        "paths of files whose relative path matches query, e.g. query 'test_' to list test files."
    ))
    path: str = Field(
        default=".",
        description=(
            "File or directory to search; directories are searched recursively. Relative "
            "paths start at the working directory; absolute and ~ paths are allowed."
        ),
    )
    glob: str = Field(default="", description=(
        "Only search files whose name or relative path matches this glob, e.g. '*.py' "
        "or 'tests/**/*.ts'. Empty means all files."
    ))
    regex: bool = Field(default=False, description=(
        "Set true to treat query as a Python-style regular expression. Matches never span lines."
    ))
    case_insensitive: bool = Field(default=False, description="Set true to ignore letter case.")
    max_results: int = Field(default=DEFAULT_SEARCH_CONFIG.default_max_results, ge=1, description=(
        "Maximum matches to return. The result says '(capped)' when it hit this limit; "
        "narrow query, path, or glob rather than raising it."
    ))
    max_line_chars: int = Field(default=DEFAULT_SEARCH_CONFIG.default_max_line_chars, ge=1, description=(
        "Content mode: each matching line is cut to this many characters."
    ))


class SearchHit(TypedDict):
    """One search result: a file path, plus its line and text in content mode.

    Files mode has no line (``None``) and an empty ``text``.
    """

    path: str
    line: int | None
    text: str


def hit_text(hit: SearchHit) -> str:
    """The result line the model reads: ``path`` or ``path:line:text``."""
    if hit["line"] is None:
        return hit["path"]
    return f"{hit['path']}:{hit['line']}:{hit['text']}"


def _strip_dot(path: str) -> str:
    return path[2:] if path.startswith("./") else path


class SearchTool(WorkspaceTool):
    name = "search"
    description = (
        "Find text inside files, or find files by path. Use it to locate definitions, "
        "callers, config keys, error strings, and files before reading them. Use it "
        "instead of grep, rg, or find in bash. "
        "mode=content (default) returns matching lines as path:line:text; mode=files "
        "returns the paths of files whose relative path matches query. The query is "
        "literal text unless regex is true, and patterns do not cross lines. Narrow the "
        "search with path (a file or directory) and glob (for example '*.py'). "
        "Hidden files, gitignored files, and common build and dependency directories "
        "such as node_modules, .venv, dist, and build are skipped; use bash if you must "
        "search those. Results are capped, so prefer a precise query. It returns lines, "
        "not whole files: open a hit with read_file using offset. Relative paths start "
        "at the working directory."
    )
    args_model = SearchArgs

    def __init__(
        self,
        workspace: str | Path,
        *,
        config: SearchConfig = DEFAULT_SEARCH_CONFIG,
    ) -> None:
        self.config = config
        # Each finished search's results, keyed by tool_call_id. EventFields
        # reads them for the protocol's ``search_results`` and
        # ``summary.matches``, the way it reads ``BashTool.exit_codes``.
        self.hits: dict[str, list[SearchHit]] = {}
        super().__init__(workspace, parallel=True)
        properties = self.parameters["properties"]
        properties["max_results"]["default"] = config.default_max_results
        properties["max_line_chars"]["default"] = config.default_max_line_chars

    def prepare_args(self, args: dict[str, object]) -> dict[str, object]:
        prepared = super().prepare_args(args)
        prepared.setdefault("max_results", self.config.default_max_results)
        prepared.setdefault("max_line_chars", self.config.default_max_line_chars)
        return prepared

    def run(
        self,
        query: str,
        mode: str = "content",
        path: str = ".",
        glob: str = "",
        regex: bool = False,
        case_insensitive: bool = False,
        max_results: int = DEFAULT_SEARCH_CONFIG.default_max_results,
        max_line_chars: int = DEFAULT_SEARCH_CONFIG.default_max_line_chars,
    ) -> str:
        mode = mode.strip().lower()
        if mode not in {"content", "files"}:
            return "error: mode must be 'content' or 'files'"
        try:
            root = self.resolve_path(path)
        except (TypeError, ValueError) as exc:
            return f"error: {exc}"
        if not root.exists():
            return f"error: path not found: {path}"

        flags = re.IGNORECASE if case_insensitive else 0
        try:
            matcher = re.compile(query if regex else re.escape(query), flags)
        except re.error as exc:
            return f"error: invalid regex: {exc}"

        limit = max(1, max_results)
        line_cap = max(1, max_line_chars)
        base = root if root.is_dir() else root.parent

        rg = find_rg() if root.is_dir() else None
        if rg is not None:
            try:
                results = self._rg_search(
                    rg, root, mode=mode, query=query, glob=glob, regex=regex,
                    case_insensitive=case_insensitive, matcher=matcher,
                    limit=limit, line_cap=line_cap,
                )
            except RgUnavailable:
                results = self._python_search(root, base, mode, glob, matcher, limit, line_cap)
        else:
            results = self._python_search(root, base, mode, glob, matcher, limit, line_cap)

        call_id = current_tool_call_id.get()
        if call_id:
            self.hits[call_id] = results
        if not results:
            return f"no {mode} matches for {query!r}"
        suffix = " (capped)" if len(results) >= limit else ""
        return f"{len(results)} {mode} matches{suffix}\n" + "\n".join(hit_text(hit) for hit in results)

    def _rg_search(
        self,
        rg: str,
        root: Path,
        *,
        mode: str,
        query: str,
        glob: str,
        regex: bool,
        case_insensitive: bool,
        matcher: re.Pattern,
        limit: int,
        line_cap: int,
    ) -> list[SearchHit]:
        """Search ``root`` (a directory) with ripgrep. Output matches the Python walker.

        ripgrep already skips hidden files, binary files, and gitignored paths;
        ``--no-require-git`` applies .gitignore outside a git checkout too, and
        the default skip directories are excluded explicitly.
        """
        command = [rg, "--color=never", "--sort=path", "--no-require-git", "--no-messages"]
        for name in sorted(DEFAULT_SKIP_DIRS):
            command += ["--glob", f"!{name}/"]
        if glob:
            command += ["--glob", glob]
        if mode == "files":
            command.append("--files")
        else:
            command += ["--line-number", "--with-filename", "--no-heading", "--null"]
            if case_insensitive:
                command.append("--ignore-case")
            if not regex:
                command.append("--fixed-strings")
            command += ["--regexp", query]
        command.append(".")

        results: list[SearchHit] = []
        try:
            process = subprocess.Popen(
                command, cwd=root, stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            )
        except OSError as exc:
            raise RgUnavailable(str(exc)) from exc
        if process.stdout is None:
            process.kill()
            process.wait()
            raise RgUnavailable("rg produced no output stream")
        capped = False
        try:
            for raw in process.stdout:
                line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
                if mode == "files":
                    relative = _strip_dot(line)
                    if not matcher.search(relative):
                        continue
                    results.append(SearchHit(path=relative, line=None, text=""))
                else:
                    path, sep, rest = line.partition("\0")
                    line_no, sep2, content = rest.partition(":")
                    if not sep or not sep2 or not line_no.isdigit():
                        continue
                    content = content.rstrip()
                    if len(content) > line_cap:
                        content = content[:line_cap] + "…"
                    results.append(SearchHit(path=_strip_dot(path), line=int(line_no), text=content))
                if len(results) >= limit:
                    capped = True
                    break
        finally:
            if capped:
                process.kill()
            process.stdout.close()
            code = process.wait()
        # 0 = matches, 1 = no matches. Anything else (e.g. a regex ripgrep
        # does not support) falls back to Python's re semantics.
        if not capped and code not in (0, 1):
            raise RgUnavailable(f"rg exited with {code}")
        return results

    def _python_search(
        self,
        root: Path,
        base: Path,
        mode: str,
        glob: str,
        matcher: re.Pattern,
        limit: int,
        line_cap: int,
    ) -> list[SearchHit]:
        results: list[SearchHit] = []
        if mode == "files":
            for file_path in self._iter_files(root, glob, base):
                relative = _display_path(file_path, base)
                if matcher.search(relative):
                    results.append(SearchHit(path=relative, line=None, text=""))
                    if len(results) >= limit:
                        break
        else:
            for file_path in self._iter_files(root, glob, base):
                relative = _display_path(file_path, base)
                for line_no, line in self._iter_text_lines(file_path):
                    if not matcher.search(line):
                        continue
                    content = line.rstrip()
                    if len(content) > line_cap:
                        content = content[:line_cap] + "…"
                    results.append(SearchHit(path=relative, line=line_no, text=content))
                    if len(results) >= limit:
                        break
                if len(results) >= limit:
                    break
        return results

    def _iter_files(self, root: Path, glob_pattern: str, base: Path):
        if root.is_file():
            yield from self._yield_file(root, glob_pattern, base)
            return
        # Depth-first in path order, the same order as ``rg --sort=path``.
        try:
            children = sorted(root.iterdir(), key=lambda path: path.name)
        except OSError:
            return
        for child in children:
            if child.is_dir():
                if self._searchable_dir(child, base):
                    yield from self._iter_files(child, glob_pattern, base)
                continue
            yield from self._yield_file(child, glob_pattern, base)

    def _yield_file(self, candidate: Path, glob_pattern: str, base: Path):
        if not candidate.is_file() or not self._searchable(candidate, base):
            return
        relative = _display_path(candidate, base)
        if glob_pattern and not (
            fnmatch.fnmatch(candidate.name, glob_pattern)
            or fnmatch.fnmatch(relative, glob_pattern)
        ):
            return
        yield candidate

    def _relative_parts(self, path: Path, base: Path) -> tuple[str, ...]:
        try:
            return path.relative_to(base).parts
        except ValueError:
            return path.parts

    def _searchable_dir(self, path: Path, base: Path) -> bool:
        relative_parts = self._relative_parts(path, base)
        if any(part in DEFAULT_SKIP_DIRS for part in relative_parts):
            return False
        if any(part.startswith(".") for part in relative_parts):
            return False
        return not is_ignored(path, base)

    def _searchable(self, path: Path, base: Path) -> bool:
        relative_parts = self._relative_parts(path, base)
        if any(part in DEFAULT_SKIP_DIRS for part in relative_parts):
            return False
        if any(part.startswith(".") for part in relative_parts):
            return False
        return not is_ignored(path, base)

    def _iter_text_lines(self, path: Path):
        try:
            with path.open("rb") as handle:
                sample = handle.read(self.config.binary_sniff_bytes)
            if b"\x00" in sample:
                return
            with path.open("r", encoding="utf-8") as handle:
                # Preserve the existing all-or-nothing treatment of invalid UTF-8
                # without holding the whole decoded file and its lines in memory.
                while handle.read(64 * 1024):
                    pass
                handle.seek(0)
                line_no = 0
                for physical_line in handle:
                    for line in physical_line.splitlines():
                        line_no += 1
                        yield line_no, line
        except (OSError, UnicodeDecodeError):
            return
