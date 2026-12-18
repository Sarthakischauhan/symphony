from __future__ import annotations

import asyncio
import base64
import logging
import os
import re
import shlex
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from coding_agent.addons.persistence.jsonl import JsonlPersistence
from coding_agent.config.config import SandboxConfig
from coding_agent.config.paths import symphony_dir
from coding_agent.sandbox.changes import current_branch, head_commit
from coding_agent.sandbox.executor import Executor
from coding_agent.sandbox.local import LocalExecutor

logger = logging.getLogger(__name__)
CLONE_TIMEOUT_SECONDS = 300
ALL_TRAFFIC = "0.0.0.0/0"
BRANCH = re.compile(r"(?!/)(?!.*(?:\.\.|//|@\{|/\.|\.lock(?:/|$)))[A-Za-z0-9_][A-Za-z0-9._/@+-]{0,199}(?<![./])")


class WorkspaceError(RuntimeError):
    pass


class WorkspaceChoiceError(WorkspaceError):
    pass


@dataclass(frozen=True)
class SessionWorkspace:
    executor: Executor
    path: Path
    repo: str = ""
    branch: str = ""
    base: str = ""

    def details(self) -> dict[str, str]:
        return {"repo": self.repo, "branch": self.branch, "base": self.base}


class Workspaces(Protocol):
    path: Path
    repos: tuple[str, ...]
    isolated: bool

    async def create(self, session_id: str, repo: str | None, branch: str | None) -> SessionWorkspace: ...

    async def attach(self, session_id: str) -> SessionWorkspace: ...

    async def fork(self, source_id: str, session_id: str) -> None: ...

    async def delete(self, session_id: str) -> None: ...

    async def close(self) -> None: ...


class LocalWorkspaces:
    repos: tuple[str, ...] = ()
    isolated = False

    def __init__(self, workspace: Path, store: JsonlPersistence) -> None:
        self.path = workspace
        self.store = store

    async def create(self, session_id: str, repo: str | None, branch: str | None) -> SessionWorkspace:
        if repo or branch:
            raise WorkspaceChoiceError("This server works in one local workspace; it does not take a repo or branch")
        executor = LocalExecutor(self.path)
        head, current = await asyncio.gather(head_commit(executor), current_branch(executor))
        return SessionWorkspace(executor, self.path, branch=current, base=head)

    async def attach(self, session_id: str) -> SessionWorkspace:
        saved = await asyncio.to_thread(self.store.details, session_id)
        return _restored(LocalExecutor(self.path), self.path, saved)

    async def fork(self, source_id: str, session_id: str) -> None:
        await asyncio.to_thread(_copy_details, self.store, source_id, session_id)

    async def delete(self, session_id: str) -> None:
        return None

    async def close(self) -> None:
        return None


class E2BWorkspaces:
    isolated = True

    def __init__(
        self,
        config: SandboxConfig,
        store: JsonlPersistence,
        *,
        sandboxes: Any = None,
        github_token: str = "",
        executor_options: Mapping[str, Path] | None = None,
    ) -> None:
        if sandboxes is None:
            from e2b import AsyncSandbox

            sandboxes = AsyncSandbox
        self.config = config
        self.store = store
        self.repos = tuple(config.allowed_repos)
        self.path = symphony_dir() / "repos"
        self.path.mkdir(parents=True, exist_ok=True)
        self._sandboxes = sandboxes
        self._github_token = github_token
        self._executor_options = dict(executor_options or {})
        self._open: dict[str, SessionWorkspace] = {}
        self._attaching: dict[str, asyncio.Lock] = {}

    async def create(self, session_id: str, repo: str | None, branch: str | None) -> SessionWorkspace:
        repo = self._allowed(repo)
        if branch and not BRANCH.fullmatch(branch):
            raise WorkspaceChoiceError("Invalid branch name")
        try:
            sandbox = await self._sandboxes.create(
                template=self.config.template,
                timeout=self.config.idle_seconds,
                metadata={"symphony_session": session_id},
                network={"allow_out": self.config.allowed_hosts, "deny_out": [ALL_TRAFFIC]},
                lifecycle={"on_timeout": "pause", "auto_resume": False},
            )
        except Exception as exc:
            raise WorkspaceError(f"Could not start a sandbox ({type(exc).__name__}: {exc})") from exc
        try:
            executor = self._executor(sandbox)
            await self._clone(executor, repo, branch)
            head, current = await asyncio.gather(head_commit(executor), current_branch(executor))
            opened = SessionWorkspace(executor, self._host_folder(repo), repo, current, head)
            details = {**opened.details(), "sandbox_id": executor.sandbox_id}
            await asyncio.to_thread(self.store.update_details, session_id, **details)
        except BaseException:
            await self._sandboxes.kill(sandbox.sandbox_id)
            raise
        self._open[session_id] = opened
        return opened

    async def attach(self, session_id: str) -> SessionWorkspace:
        async with self._attaching.setdefault(session_id, asyncio.Lock()):
            if session_id in self._open:
                return self._open[session_id]
            saved = await asyncio.to_thread(self.store.details, session_id)
            sandbox_id = saved.get("sandbox_id")
            if not sandbox_id:
                raise WorkspaceError("This session has no sandbox; start a new one")
            try:
                sandbox = await self._connect(sandbox_id)
            except Exception as exc:
                raise WorkspaceError(f"The session's sandbox is unavailable ({type(exc).__name__}: {exc})") from exc
            opened = _restored(self._executor(sandbox), self._host_folder(saved["repo"]), saved)
            self._open[session_id] = opened
            return opened

    async def fork(self, source_id: str, session_id: str) -> None:
        source = await self.attach(source_id)
        try:
            sandbox = await source.executor.live()
            [forked] = await sandbox.fork(timeout=self.config.idle_seconds, count=1)
            if isinstance(forked, Exception):
                raise forked
        except Exception as exc:
            raise WorkspaceError(f"Could not fork the session's sandbox ({type(exc).__name__}: {exc})") from exc
        await asyncio.to_thread(
            self.store.update_details, session_id, **source.details(), sandbox_id=forked.sandbox_id
        )

    async def delete(self, session_id: str) -> None:
        saved = await asyncio.to_thread(self.store.details, session_id)
        sandbox_id = saved.get("sandbox_id")
        if sandbox_id:
            try:
                await self._sandboxes.kill(sandbox_id)
            except Exception as exc:
                raise WorkspaceError(f"Could not delete the sandbox ({type(exc).__name__}: {exc})") from exc
        self._open.pop(session_id, None)
        self._attaching.pop(session_id, None)

    async def close(self) -> None:
        opened = list(self._open.items())
        self._open.clear()
        results = await asyncio.gather(*(item.executor.close() for _, item in opened), return_exceptions=True)
        for (session_id, _), result in zip(opened, results, strict=True):
            if isinstance(result, Exception):
                logger.warning("Sandbox of session %s was not paused: %s", session_id, result)

    def _allowed(self, repo: str | None) -> str:
        if repo is None and len(self.repos) == 1:
            return self.repos[0]
        if repo is None:
            raise WorkspaceChoiceError("Choose a repo: " + (", ".join(self.repos) or "none are allowed yet"))
        if repo not in self.repos:
            raise WorkspaceChoiceError(f"Repo {repo} is not in sandbox.allowed_repos")
        return repo

    def _host_folder(self, repo: str) -> Path:
        folder = self.path / repo
        folder.mkdir(parents=True, exist_ok=True)
        return folder

    def _executor(self, sandbox: Any) -> Any:
        from coding_agent.sandbox.e2b import E2BExecutor

        return E2BExecutor(sandbox, self._connect, **self._executor_options)

    async def _connect(self, sandbox_id: str) -> Any:
        return await self._sandboxes.connect(sandbox_id, timeout=self.config.idle_seconds)

    async def _clone(self, executor: Executor, repo: str, branch: str | None) -> None:
        url = f"https://github.com/{repo}.git"
        target = shlex.quote(str(executor.workspace))
        choice = f"--branch {shlex.quote(branch)} " if branch else ""
        identity = (
            f"cd {target} && git config user.name Symphony && git config user.email symphony@users.noreply.github.com"
        )
        cloned = await executor.run(
            f"git clone --quiet --filter=blob:none {choice}-- {shlex.quote(url)} {target} && {identity}",
            executor.home, CLONE_TIMEOUT_SECONDS, env={"GIT_TERMINAL_PROMPT": "0"},
        )
        if cloned.exit_code == 0:
            return
        if not self._github_token:
            reason = cloned.output.decode("utf-8", errors="replace").strip().splitlines()[-1:]
            raise WorkspaceError(f"Could not clone {repo}" + (f": {reason[0]}" if reason else ""))
        bundle = await _private_bundle(url, branch, self._github_token)
        upload = executor.home / "repository.bundle"
        await asyncio.to_thread(executor.write_file, upload, bundle)
        source = shlex.quote(str(upload))
        unpacked = await executor.run(
            f"rm -rf {target} && git clone --quiet {choice}-- {source} {target} && {identity} "
            f"&& git remote set-url origin {shlex.quote(url)} && rm -f {source}",
            executor.home, CLONE_TIMEOUT_SECONDS,
        )
        if unpacked.exit_code != 0:
            raise WorkspaceError(f"Could not unpack {repo} in the sandbox")


async def _private_bundle(url: str, branch: str | None, token: str) -> bytes:
    basic = base64.b64encode(f"x-access-token:{token}".encode()).decode()
    quiet = {name: value for name, value in os.environ.items() if not name.startswith(("GIT_TRACE", "GIT_CURL"))}
    environment = {
        **quiet,
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_CONFIG_COUNT": "1",
        "GIT_CONFIG_KEY_0": "http.https://github.com/.extraheader",
        "GIT_CONFIG_VALUE_0": f"Authorization: Basic {basic}",
    }
    with tempfile.TemporaryDirectory(prefix="symphony-clone-") as folder:
        bare = f"{folder}/repository.git"
        choice = ["--branch", branch] if branch else []
        await _host_git(["clone", "--quiet", "--bare", *choice, "--", url, bare], environment)
        await _host_git(["-C", bare, "bundle", "create", "--quiet", f"{folder}/bundle", "HEAD", "--branches"], environment)
        return await asyncio.to_thread(Path(f"{folder}/bundle").read_bytes)


async def _host_git(arguments: list[str], environment: dict[str, str]) -> None:
    process = await asyncio.create_subprocess_exec(
        "git", *arguments, env=environment,
        stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        code = await asyncio.wait_for(process.wait(), CLONE_TIMEOUT_SECONDS)
    except BaseException:
        if process.returncode is None:
            process.kill()
            await process.wait()
        raise
    if code != 0:
        raise WorkspaceError("Could not fetch the repository with the configured GitHub token")


def _restored(executor: Executor, path: Path, saved: Mapping[str, Any]) -> SessionWorkspace:
    return SessionWorkspace(executor, path, *(str(saved.get(name) or "") for name in ("repo", "branch", "base")))


def _copy_details(store: JsonlPersistence, source_id: str, session_id: str) -> None:
    saved = store.details(source_id)
    store.update_details(session_id, **{name: saved[name] for name in ("repo", "branch", "base") if name in saved})
