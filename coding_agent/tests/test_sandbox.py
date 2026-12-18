import asyncio
import importlib.util
import os
import shutil
import time
from pathlib import Path

import pytest
from coding_agent.addons.approvals import ApprovalAddon, ApprovalPolicy, SandboxApprovalPolicy
from coding_agent.addons.persistence.jsonl import JsonlPersistence
from coding_agent.config.config import ApprovalConfig, SandboxConfig
from coding_agent.sandbox import e2b as e2b_module
from coding_agent.sandbox.changes import ChangesError, session_diff
from coding_agent.sandbox.local import LocalExecutor
from coding_agent.sandbox.workspaces import E2BWorkspaces, LocalWorkspaces, WorkspaceChoiceError, WorkspaceError
from coding_agent.session import sandbox_instructions
from coding_agent.tools.bash import BashTool, CommandFailed
from coding_agent.tools.patch import PatchTool
from coding_agent.tools.read_file import ReadFileTool
from coding_agent.tools.search import SearchTool
from coding_agent.tools.toolset import build_tools
from coding_agent.tools.write_file import WriteFileTool
from fake_e2b import FakeSandboxes, git, make_origin

from core_harness import EventSink

SECRET = "sk-host-secret-value"


@pytest.fixture
def origin(tmp_path):
    return make_origin(tmp_path / "origin")


@pytest.fixture
def service(tmp_path, origin, monkeypatch):
    monkeypatch.setenv("SYMPHONY_HOME", str(tmp_path / "symphony"))
    monkeypatch.setenv("ANTHROPIC_API_KEY", SECRET)
    monkeypatch.setenv("E2B_API_KEY", SECRET)
    return FakeSandboxes(tmp_path / "sandbox", origin=origin)


@pytest.fixture
def workspaces(tmp_path, service):
    config = SandboxConfig(allowed_repos=["octo/demo"])
    store = JsonlPersistence(tmp_path / "sessions")
    return E2BWorkspaces(config, store, sandboxes=service, executor_options=service.executor_options)


async def opened(workspaces, session_id="s1"):
    return await workspaces.create(session_id, "octo/demo", None)


def test_create_clones_the_repo_and_records_where_it_started(workspaces, service):
    async def run():
        return await opened(workspaces)

    session = asyncio.run(run())
    assert (session.repo, session.branch, len(session.base)) == ("octo/demo", "main", 40)
    assert (service.workspace / "README.md").read_text() == "# Demo\n"
    saved = workspaces.store.details("s1")
    assert saved == {"repo": "octo/demo", "branch": "main", "base": session.base, "sandbox_id": "sbx1"}
    options = service.created[0]
    assert options["network"]["deny_out"] == ["0.0.0.0/0"]
    assert "github.com" in options["network"]["allow_out"]
    assert options["lifecycle"]["on_timeout"] == "pause"


def test_no_host_credential_reaches_a_sandbox(workspaces, service):
    async def run():
        session = await opened(workspaces)
        return await BashTool(session.executor).execute(sink=None, args={"command": "env"})

    output = asyncio.run(run())
    assert "PATH=" in output and SECRET not in output
    assert SECRET not in repr(service.created) and SECRET not in repr(service.commands)


def test_private_clone_uses_the_token_on_the_host_only(tmp_path, service, origin, monkeypatch):
    (service.home / ".gitconfig").write_text('[url "/nowhere/"]\n\tinsteadOf = https://github.com/\n')
    host = tmp_path / "host.gitconfig"
    host.write_text(f'[url "{origin}/"]\n\tinsteadOf = https://github.com/\n')
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(host))
    workspaces = E2BWorkspaces(
        SandboxConfig(allowed_repos=["octo/demo"]), JsonlPersistence(tmp_path / "sessions"),
        sandboxes=service, github_token=SECRET, executor_options=service.executor_options,
    )

    session = asyncio.run(opened(workspaces))

    assert (service.workspace / "app.py").exists() and session.branch == "main"
    assert git(service.workspace, "config", "--get", "remote.origin.url") == "https://github.com/octo/demo.git"
    assert not (service.home / "repository.bundle").exists()
    assert SECRET not in repr(service.commands)
    for path in service.home.rglob("*"):
        assert not path.is_file() or SECRET.encode() not in path.read_bytes()


def test_failed_clone_kills_the_sandbox(tmp_path, service):
    workspaces = E2BWorkspaces(
        SandboxConfig(allowed_repos=["octo/missing"]), JsonlPersistence(tmp_path / "sessions"),
        sandboxes=service, executor_options=service.executor_options,
    )
    with pytest.raises(WorkspaceError, match="Could not clone octo/missing"):
        asyncio.run(workspaces.create("s1", "octo/missing", None))
    assert service.killed == ["sbx1"] and not service.live


@pytest.mark.parametrize(("repo", "branch"), [("other/repo", None), ("octo/demo", "--upload-pack=x"), ("octo/demo", "a..b")])
def test_refuses_repos_and_branches_before_starting_a_sandbox(workspaces, service, repo, branch):
    with pytest.raises(WorkspaceChoiceError):
        asyncio.run(workspaces.create("s1", repo, branch))
    assert service.created == []


def test_tools_work_inside_the_sandbox(workspaces, service):
    async def run():
        executor = (await opened(workspaces)).executor
        call = {
            "write": WriteFileTool(executor), "read": ReadFileTool(executor),
            "patch": PatchTool(executor), "bash": BashTool(executor),
        }
        results = [
            await call["write"].execute(sink=None, args={"path": "src/new.py", "content": "alpha = 1\n"}),
            await call["read"].execute(sink=None, args={"path": "src/new.py"}),
            await call["patch"].execute(sink=None, args={"path": "src/new.py", "old_str": "alpha", "new_str": "beta"}),
            await call["bash"].execute(sink=None, args={"command": "cat src/new.py && pwd"}),
            await call["read"].execute(sink=None, args={"path": "missing.py"}),
        ]
        with pytest.raises(CommandFailed) as failed:
            await call["bash"].execute(sink=None, args={"command": "echo no >&2; exit 3"})
        return results, failed.value.exit_code

    (_, read, _, shown, missing), code = asyncio.run(run())
    assert "alpha = 1" in read
    assert "beta = 1" in shown and str(service.workspace) in shown
    assert "file not found" in missing
    assert code == 3


async def search_sandbox(workspaces, query):
    executor = (await opened(workspaces)).executor
    return await SearchTool(executor).execute(sink=None, args={"query": query})


@pytest.mark.skipif(shutil.which("rg") is None, reason="ripgrep is not installed")
def test_search_runs_inside_the_sandbox(workspaces):
    assert "app.py" in asyncio.run(search_sandbox(workspaces, "two"))


def test_search_names_a_template_without_ripgrep(workspaces, service):
    missing = service.bin / "rg"
    missing.write_text("#!/bin/sh\nexit 127\n")
    missing.chmod(0o755)
    assert "ripgrep is not installed" in asyncio.run(search_sandbox(workspaces, "two"))


def test_command_timeout_stops_the_whole_process_group(workspaces):
    async def run():
        executor = (await opened(workspaces)).executor
        started = time.monotonic()
        result = await executor.run("echo $$; sleep 30 & echo $!; wait", executor.workspace, 1)
        return result, time.monotonic() - started

    result, elapsed = asyncio.run(run())
    assert result.timed_out
    pids = [int(pid) for pid in result.output.split()]
    assert len(pids) == 2 and elapsed < 15
    for pid in pids:
        with pytest.raises(ProcessLookupError):
            os.kill(pid, 0)


def test_background_job_logs_inside_the_sandbox(workspaces, service):
    async def run():
        executor = (await opened(workspaces)).executor
        process = await executor.start_background("echo out; echo err >&2", executor.workspace, service.jobs / "j.log")
        code = await process.wait()
        return code, await process.tail(1000)

    code, tail = asyncio.run(run())
    assert code == 0 and tail.split() == ["out", "err"]


def test_sync_file_access_on_the_loop_is_an_error(workspaces):
    async def run():
        executor = (await opened(workspaces)).executor
        with pytest.raises(RuntimeError, match="off the event loop"):
            executor.stat(executor.workspace)

    asyncio.run(run())


def test_idle_sandbox_is_reconnected_before_use(workspaces, service, monkeypatch):
    async def run():
        executor = (await opened(workspaces)).executor
        await executor.run("true", executor.workspace, 5)
        assert service.connected == []
        later = time.time() + 3600
        monkeypatch.setattr(e2b_module.time, "time", lambda: later)
        await executor.run("true", executor.workspace, 5)
        await executor.run("true", executor.workspace, 5)

    asyncio.run(run())
    assert service.connected == ["sbx1"]


def test_attach_after_restart_then_delete(tmp_path, workspaces, service):
    async def run():
        first = await opened(workspaces)
        await workspaces.close()
        restarted = E2BWorkspaces(
            workspaces.config, workspaces.store, sandboxes=service, executor_options=service.executor_options
        )
        again = await restarted.attach("s1")
        assert (again.repo, again.base) == (first.repo, first.base)
        await restarted.delete("s1")
        with pytest.raises(WorkspaceError, match="unavailable"):
            await restarted.attach("s1")

    asyncio.run(run())
    assert service.paused == ["sbx1"] and service.killed == ["sbx1"]


def test_diff_covers_edits_new_files_and_commits_without_touching_the_index(workspaces, service):
    async def run():
        session = await opened(workspaces)
        folder = service.workspace
        (folder / "app.py").write_text("print('one')\nprint('three')\n")
        (folder / "new file.txt").write_text("a\nb\n")
        (folder / "logo.bin").write_bytes(b"\0\1\2")
        git(folder, "rm", "--quiet", "README.md")
        git(folder, "commit", "--quiet", "-m", "agent commit")
        before = git(folder, "status", "--porcelain")
        diff = await session_diff(session.executor, session.base)
        assert git(folder, "status", "--porcelain") == before
        return session, diff

    session, diff = asyncio.run(run())
    data = diff.to_json()
    files = {item["path"]: item for item in data["files"]}
    assert data["base"] == session.base
    assert {path: item["status"] for path, item in files.items()} == {
        "README.md": "D", "app.py": "M", "logo.bin": "A", "new file.txt": "A",
    }
    assert (files["app.py"]["added"], files["app.py"]["removed"]) == (1, 1)
    assert "+print('three')" in files["app.py"]["patch"] and "README" not in files["app.py"]["patch"]
    assert (data["added"], data["removed"]) == (3, 2)


def test_untouched_session_has_an_empty_diff(workspaces):
    async def run():
        session = await opened(workspaces)
        return (await session_diff(session.executor, session.base)).to_json(), session.base

    data, base = asyncio.run(run())
    assert data == {"base": base, "files": [], "added": 0, "removed": 0}


def test_oversized_diff_keeps_every_file_and_drops_only_early_patches(workspaces, service):
    async def run():
        session = await opened(workspaces)
        (service.workspace / "a.txt").write_text("x\n" * 20_000)
        (service.workspace / "z.txt").write_text("last\n")
        return await session_diff(session.executor, session.base, max_bytes=4000)

    files = {item.path: item for item in asyncio.run(run()).files}
    assert files["a.txt"].added == 20_000 and files["a.txt"].patch == ""
    assert "+last" in files["z.txt"].patch


def test_local_diff_matches_and_needs_a_base(tmp_path, origin):
    folder = tmp_path / "clone"
    git(tmp_path, "clone", "--quiet", str(origin / "octo/demo.git"), str(folder))
    workspaces = LocalWorkspaces(folder, JsonlPersistence(tmp_path / "sessions"))

    async def run():
        session = await workspaces.create("s1", None, None)
        (folder / "app.py").write_text("print('one')\n")
        return await session_diff(session.executor, session.base)

    assert asyncio.run(run()).removed == 1
    with pytest.raises(ChangesError):
        asyncio.run(session_diff(LocalExecutor(folder), ""))
    with pytest.raises(WorkspaceChoiceError):
        asyncio.run(workspaces.create("s2", "octo/demo", None))


def test_isolated_sessions_get_only_tools_that_run_in_the_sandbox(workspaces, tmp_path):
    async def run():
        executor = (await opened(workspaces)).executor
        return {tool.name for tool in build_tools(executor)}, {tool.name for tool in build_tools(tmp_path)}

    isolated, local = asyncio.run(run())
    assert {"bash", "read_file", "write_file", "patch", "search"} <= isolated
    assert isolated < local
    assert not {"generate_image", "create_artifact", "update_artifact", "delete_artifact"} & isolated


def test_project_instructions_come_from_the_sandbox(workspaces):
    async def run():
        executor = (await opened(workspaces)).executor
        return await asyncio.to_thread(sandbox_instructions, executor)

    text = asyncio.run(run())
    assert "isolated Linux sandbox" in text and "Use tabs in this repository." in text


def test_sandbox_approvals_ask_only_for_effects_outside(tmp_path):
    policy = SandboxApprovalPolicy(tmp_path)
    open_mode = ApprovalConfig(mode="always_allow", require_for_mcp=False)
    call = {"action": "call", "server": "github", "tool": "push_files", "arguments": {}}
    for name, arguments in (("bash", {"command": "rm -rf /"}), ("write_file", {"path": "/etc/x"}), ("patch", {"path": "a"})):
        assert policy.prompt_for(open_mode, name, arguments) == ""
    assert policy.prompt_for(open_mode, "mcp", call)
    assert ApprovalPolicy(tmp_path).prompt_for(open_mode, "mcp", call) == ""
    assert policy.choices == ("Allow once", "Deny")
    child = ApprovalAddon(tmp_path, EventSink(), approvals=open_mode, policy=policy).fork_for_child(None)
    assert child.policy is policy and child.approvals is open_mode
    assert ApprovalAddon(tmp_path, EventSink(), approvals=open_mode).fork_for_child(None) is None


def test_benchmark_script_reports_every_step(workspaces, service):
    script = Path(__file__).resolve().parents[2] / "bench" / "sandbox.py"
    spec = importlib.util.spec_from_file_location("sandbox_benchmark", script)
    benchmark = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(benchmark)

    found = asyncio.run(benchmark.measure(workspaces, "octo/demo", "bench"))

    assert set(found) == set(benchmark.STEPS) and all(seconds > 0 for seconds in found.values())
    assert service.paused == service.killed == ["sbx1"] and service.connected == ["sbx1"]
    table = benchmark.report([found], repo="octo/demo", template="base")
    assert all(step in table for step in benchmark.STEPS)


@pytest.mark.skipif(os.environ.get("SYMPHONY_E2B_LIVE") != "1", reason="set SYMPHONY_E2B_LIVE=1 to use a real sandbox")
def test_live_sandbox(tmp_path, monkeypatch):
    monkeypatch.setenv("SYMPHONY_HOME", str(tmp_path / "symphony"))
    repo = os.environ.get("SYMPHONY_E2B_LIVE_REPO", "octocat/Hello-World")
    template = os.environ.get("SYMPHONY_E2B_TEMPLATE", "base")
    workspaces = E2BWorkspaces(
        SandboxConfig(template=template, allowed_repos=[repo]), JsonlPersistence(tmp_path / "sessions")
    )

    async def run():
        session = await workspaces.create("live", repo, None)
        try:
            bash = BashTool(session.executor)
            environment = await bash.execute(sink=None, args={"command": "env"})
            assert os.environ["E2B_API_KEY"] not in environment
            assert not [line for line in environment.splitlines() if "API_KEY" in line or "TOKEN" in line]
            assert (await bash.execute(sink=None, args={"command": "hostname"})).strip() != os.uname().nodename
            await WriteFileTool(session.executor).execute(sink=None, args={"path": "note.txt", "content": "hello\n"})
            assert "hello" in await ReadFileTool(session.executor).execute(sink=None, args={"path": "note.txt"})
            diff = await session_diff(session.executor, session.base)
            assert [item.path for item in diff.files] == ["note.txt"]
        finally:
            await workspaces.delete("live")

    asyncio.run(run())
