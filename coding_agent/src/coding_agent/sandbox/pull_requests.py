from __future__ import annotations

import asyncio
import json
import re
import shlex
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Any, Protocol

from coding_agent.mcp_client.manager import McpManager, describe_error
from coding_agent.mcp_client.results import convert_result
from coding_agent.sandbox.changes import FileChange, session_diff
from coding_agent.sandbox.workspaces import BRANCH, SessionWorkspace

EXECUTABLE = "100755"
TEXT_MODES = frozenset({"100644", EXECUTABLE})
MAX_PUSH_BYTES = 10 * 1024 * 1024
MAX_NEW_COMMITS = 50
MAX_RESPONSE_CHARS = 8 * 1024 * 1024
LISTED_FILES = 40
PULL_URL = re.compile(r"https://[^\s\"]+/pull/(\d+)")
GITHUB_TOOLS = ("list_commits", "get_commit", "create_branch", "push_files", "delete_file", "create_pull_request")
Remember = Callable[[dict[str, Any]], Awaitable[None]]


class PullRequestError(RuntimeError):
    pass


class GitHubError(PullRequestError):
    pass


class GitHub(Protocol):
    async def call(self, tool: str, **arguments: Any) -> Any: ...


class McpGitHub:
    def __init__(self, manager: McpManager, server: str) -> None:
        self.manager = manager
        self.server = server

    async def call(self, tool: str, **arguments: Any) -> Any:
        try:
            connection = await self.manager.ready(self.server)
            result = await connection.call(tool, arguments)
        except Exception as exc:
            raise GitHubError(f"GitHub {tool} failed: {describe_error(exc)}") from exc
        content, failed = convert_result(result, max_chars=MAX_RESPONSE_CHARS)
        if failed or not isinstance(content, str):
            raise GitHubError(f"GitHub {tool} failed: {str(content)[:500]}")
        try:
            return json.loads(content)
        except ValueError:
            return content


@dataclass(frozen=True)
class PullRequestPlan:
    repo: str
    target: str
    base: str
    branch: str
    title: str
    body: str
    files: Mapping[str, str]
    deleted: tuple[str, ...]
    lost_modes: tuple[str, ...]
    saved: Mapping[str, Any]

    @property
    def paths(self) -> frozenset[str]:
        return frozenset(self.files) | frozenset(self.deleted)

    def question(self) -> str:
        listed = [*(f"  {path}" for path in self.files), *(f"  {path} (deleted)" for path in self.deleted)]
        if len(listed) > LISTED_FILES:
            listed = [*listed[:LISTED_FILES], f"  … and {len(listed) - LISTED_FILES} more"]
        action = "Update the pull request" if self.saved.get("url") else "Open a pull request"
        lines = [f"{action} on {self.repo}?", f"{self.branch} → {self.target}", self.title, *listed]
        if self.lost_modes:
            lines.append("These files lose their executable bit on GitHub: " + ", ".join(self.lost_modes))
        return "\n".join(lines)


async def plan_pull_request(
    workspace: SessionWorkspace,
    saved: Mapping[str, Any],
    *,
    title: str,
    body: str,
    branch: str,
) -> PullRequestPlan:
    if not (workspace.repo and workspace.branch and workspace.base):
        raise PullRequestError("This session has no GitHub repository to open a pull request on")
    if branch == workspace.branch or not BRANCH.fullmatch(branch):
        raise PullRequestError("Choose a valid branch other than the one the session started from")
    saved = saved if saved.get("branch") == branch else {}
    changes = (await session_diff(workspace.executor, workspace.base)).files
    if not changes:
        raise PullRequestError("This session has not changed any files")
    for change in changes:
        if change.status != "D" and change.mode not in TEXT_MODES:
            raise PullRequestError(f"{change.path} is a link or submodule, which the GitHub connector cannot push")
    files = {change.path: await _content(workspace, change) for change in changes if change.status != "D"}
    deleted = [change.path for change in changes if change.status == "D"]
    for path, state in saved.get("pushed", {}).items():
        if path in files or path in deleted:
            continue
        original = await _original(workspace, path)
        if original is not None:
            files[path] = original
        elif state != "deleted":
            deleted.append(path)
    if sum(len(text.encode()) for text in files.values()) > MAX_PUSH_BYTES:
        raise PullRequestError(f"The changed files are over {MAX_PUSH_BYTES // (1024 * 1024)} MiB")
    lost = tuple(change.path for change in changes if change.mode == EXECUTABLE)
    return PullRequestPlan(
        workspace.repo, workspace.branch, workspace.base, branch, title, body, files, tuple(deleted), lost, saved
    )


async def publish_pull_request(github: GitHub, plan: PullRequestPlan, remember: Remember) -> dict[str, Any]:
    owner, _, name = plan.repo.partition("/")
    repo = {"owner": owner, "repo": name}
    state: dict[str, Any] = {"pushed": {}, **plan.saved, "branch": plan.branch}
    if not plan.saved:
        await _check_target(github, repo, plan)
        await github.call("create_branch", **repo, branch=plan.branch, from_branch=plan.target)
        await remember(state)
    if plan.files:
        files = [{"path": path, "content": content} for path, content in plan.files.items()]
        await github.call("push_files", **repo, branch=plan.branch, files=files, message=plan.title)
        state["pushed"] = {**state["pushed"], **dict.fromkeys(plan.files, "present")}
        await remember(state)
    for path in plan.deleted:
        if state["pushed"].get(path) == "deleted":
            continue
        await github.call("delete_file", **repo, branch=plan.branch, path=path, message=f"Delete {path}")
        state["pushed"] = {**state["pushed"], path: "deleted"}
        await remember(state)
    if not state.get("url"):
        opened = await github.call(
            "create_pull_request", **repo, title=plan.title, body=plan.body, head=plan.branch, base=plan.target
        )
        address = opened.get("html_url") or opened.get("url") if isinstance(opened, dict) else opened
        found = PULL_URL.search(str(address))
        if found is None:
            raise GitHubError("GitHub opened the pull request but did not return its address")
        state |= {"url": found[0], "number": int(found[1])}
        await remember(state)
    return {"url": state["url"], "number": state["number"], "branch": plan.branch}


async def _check_target(github: GitHub, repo: Mapping[str, str], plan: PullRequestPlan) -> None:
    commits = await github.call("list_commits", **repo, sha=plan.target, perPage=MAX_NEW_COMMITS)
    if not isinstance(commits, list):
        raise GitHubError(f"GitHub did not list the commits of {plan.target}")
    heads = [str(commit["sha"]) for commit in commits]
    if plan.base not in heads:
        raise PullRequestError(f"{plan.target} has moved too far since this session started; start a new session")
    for sha in heads[: heads.index(plan.base)]:
        commit = await github.call("get_commit", **repo, sha=sha)
        touched = {str(item["filename"]) for item in commit.get("files") or ()}
        if overlap := sorted(touched & plan.paths):
            raise PullRequestError(
                f"{plan.target} has newer changes to {', '.join(overlap[:5])}; start a new session to avoid undoing them"
            )


async def _content(workspace: SessionWorkspace, change: FileChange) -> str:
    executor = workspace.executor
    handle = await asyncio.to_thread(executor.read_file, executor.workspace / change.path)
    with handle:
        return _text(change.path, handle.read(MAX_PUSH_BYTES + 1))


async def _original(workspace: SessionWorkspace, path: str) -> str | None:
    name = shlex.quote(f"{workspace.base}:{path}")
    shown = await workspace.executor.run(
        f"git cat-file -e {name} 2>/dev/null || exit 3; git show {name}",
        workspace.executor.workspace, 30, max_output_bytes=MAX_PUSH_BYTES,
    )
    if shown.exit_code == 3:
        return None
    if shown.exit_code != 0 or shown.truncated:
        raise PullRequestError(f"Could not read the original {path}")
    return _text(path, shown.output)


def _text(path: str, data: bytes) -> str:
    if b"\0" in data:
        raise PullRequestError(f"{path} is a binary file, which the GitHub connector cannot push")
    try:
        return data.decode("utf-8")
    except UnicodeError:
        raise PullRequestError(f"{path} is not UTF-8 text, which the GitHub connector cannot push") from None
