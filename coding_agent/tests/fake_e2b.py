"""An in-memory stand-in for the E2B service: each sandbox is a temp folder and its commands are local processes."""

import asyncio
import os
import shutil
import signal
import subprocess
from pathlib import Path
from types import SimpleNamespace

from e2b import CommandExitException, FileNotFoundException, FileType, SandboxException

TIMEOUT_SHIM = '#!/bin/sh\nshift 2\nexec "$@"\n'


class FakeSandboxes:
    """What ``AsyncSandbox`` offers at class level: create, connect and kill."""

    def __init__(self, root: Path, *, origin: Path | None = None) -> None:
        self.home = root / "home"
        self.workspace = self.home / "workspace"
        self.jobs = root / "jobs"
        self.bin = root / "bin"
        for folder in (self.home, self.bin):
            folder.mkdir(parents=True)
        shim = self.bin / "timeout"
        shim.write_text(TIMEOUT_SHIM)
        shim.chmod(0o755)
        if origin is not None:
            (self.home / ".gitconfig").write_text(f'[url "{origin}/"]\n\tinsteadOf = https://github.com/\n')
        self.live: dict[str, FakeSandbox] = {}
        self.created: list[dict] = []
        self.connected: list[str] = []
        self.killed: list[str] = []
        self.paused: list[str] = []
        self.commands: list[tuple[str, dict]] = []

    @property
    def executor_options(self) -> dict[str, Path]:
        return {"workspace": self.workspace, "home": self.home, "jobs_dir": self.jobs}

    async def create(self, **options):
        self.created.append(options)
        return self._add()

    async def connect(self, sandbox_id, *, timeout):
        self.connected.append(sandbox_id)
        if sandbox_id not in self.live:
            raise SandboxException(f"sandbox {sandbox_id} not found")
        return self.live[sandbox_id]

    async def kill(self, sandbox_id):
        self.killed.append(sandbox_id)
        return self.live.pop(sandbox_id, None) is not None

    def _add(self):
        sandbox = FakeSandbox(self, f"sbx{len(self.live) + len(self.killed) + 1}")
        self.live[sandbox.sandbox_id] = sandbox
        return sandbox


class FakeSandbox:
    def __init__(self, service: FakeSandboxes, sandbox_id: str) -> None:
        self.service = service
        self.sandbox_id = sandbox_id
        self.files = FakeFiles()
        self.commands = FakeCommands(service)

    async def pause(self):
        self.service.paused.append(self.sandbox_id)

    async def fork(self, *, timeout, count):
        return [self.service._add() for _ in range(count)]


class FakeFiles:
    async def get_info(self, path):
        return _info(Path(path))

    async def list(self, path):
        return [_info(child) for child in Path(path).iterdir()]

    async def read(self, path, *, format):
        assert format == "bytes"
        return bytearray(Path(path).read_bytes())

    async def write(self, path, data):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        Path(path).write_bytes(data)


class FakeCommands:
    def __init__(self, service: FakeSandboxes) -> None:
        self.service = service

    async def run(self, cmd, *, background=False, envs=None, cwd=None, on_stdout=None, on_stderr=None, timeout=60,
                  retain_output=True):
        self.service.commands.append((cmd, dict(envs or {})))
        process = await asyncio.create_subprocess_exec(
            "/bin/bash", "-c", cmd, cwd=cwd, env=self._environment(envs), start_new_session=True,
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        handle = FakeHandle(process, on_stdout, on_stderr)
        return handle if background else await handle.wait()

    def _environment(self, envs):
        path = os.pathsep.join([str(self.service.bin), os.environ["PATH"]])
        return {"PATH": path, "HOME": str(self.service.home), **(envs or {})}


class FakeHandle:
    def __init__(self, process, on_stdout, on_stderr) -> None:
        self.process = process
        self.pid = process.pid
        self.reads = asyncio.gather(self._pump(process.stdout, on_stdout), self._pump(process.stderr, on_stderr))

    async def _pump(self, reader, handler):
        while chunk := await reader.read(4096):
            if handler is not None:
                handler(chunk.decode("utf-8", errors="replace"))

    async def wait(self):
        await self.reads
        code = await self.process.wait()
        if code:
            raise CommandExitException(exit_code=code, stdout="", stderr="", error=None)
        return SimpleNamespace(exit_code=0)

    async def kill(self):
        os.killpg(self.pid, signal.SIGKILL)


def _info(path: Path):
    if not path.exists():
        raise FileNotFoundException(f"path not found: {path}")
    kind = FileType.DIR if path.is_dir() else FileType.FILE
    link = path.is_symlink()
    return SimpleNamespace(
        name=path.name,
        type=FileType.SYMLINK if link else kind,
        symlink_target_type=kind if link else None,
        size=path.stat().st_size,
    )


def git(folder: Path, *arguments: str) -> str:
    command = ["git", "-c", "user.name=Test", "-c", "user.email=test@example.com", *arguments]
    return subprocess.run(command, cwd=folder, check=True, capture_output=True, text=True).stdout.strip()


def make_origin(root: Path, repo: str = "octo/demo") -> Path:
    """A folder that answers for https://github.com/, holding ``repo`` with one commit on ``main``."""
    source = root / "source"
    source.mkdir(parents=True)
    git(source, "init", "--quiet", "--initial-branch=main")
    (source / "README.md").write_text("# Demo\n")
    (source / "app.py").write_text("print('one')\nprint('two')\n")
    (source / "AGENTS.md").write_text("Use tabs in this repository.\n")
    git(source, "add", "-A")
    git(source, "commit", "--quiet", "-m", "first")
    bare = root / "github" / f"{repo}.git"
    bare.parent.mkdir(parents=True)
    git(root, "clone", "--quiet", "--bare", str(source), str(bare))
    git(bare, "config", "uploadpack.allowFilter", "true")
    shutil.rmtree(source)
    return root / "github"
