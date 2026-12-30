from __future__ import annotations

import asyncio
import contextlib
import os
import signal
from collections.abc import Iterator
from pathlib import Path

import pytest
from coding_agent.tools.bash import BashTool, CommandTimedOut, stop_process_group

IGNORES_SIGTERM = (
    "python3 -c \"import os,signal,time; signal.signal(signal.SIGTERM, signal.SIG_IGN); "
    "open('child.pid','w').write(str(os.getpid())); time.sleep(60)\""
)


@pytest.fixture
def child_pid_file(tmp_path: Path) -> Iterator[Path]:
    path = tmp_path / "child.pid"
    yield path
    if path.exists():
        with contextlib.suppress(ProcessLookupError):
            os.kill(int(path.read_text()), signal.SIGKILL)


async def _wait_until_gone(pid: int) -> bool:
    for _ in range(100):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        await asyncio.sleep(0.02)
    return False


@pytest.mark.slow
@pytest.mark.parametrize(
    "command",
    [
        pytest.param("sleep 60 & echo $! > child.pid; echo ready", id="shell-exited-first"),
        pytest.param(f"{IGNORES_SIGTERM} > /dev/null 2>&1 & sleep 60", id="child-ignores-sigterm"),
    ],
)
def test_timeout_kills_backgrounded_children(tmp_path: Path, child_pid_file: Path, command: str) -> None:
    async def _run() -> tuple[str, bool]:
        with pytest.raises(CommandTimedOut) as failed:
            await BashTool(tmp_path).execute(sink=None, args={"command": command, "timeout": 1})
        return str(failed.value), await _wait_until_gone(int(child_pid_file.read_text()))

    result, gone = asyncio.run(_run())
    assert result.startswith("timed out after 1s")
    assert gone


def test_cancel_kills_a_child_that_outlived_its_shell(tmp_path: Path, child_pid_file: Path) -> None:
    async def _run() -> bool:
        command = "sleep 60 & echo $! > child.pid"
        task = asyncio.create_task(BashTool(tmp_path).execute(sink=None, args={"command": command, "timeout": 30}))
        await asyncio.sleep(0.5)
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        return await _wait_until_gone(int(child_pid_file.read_text()))

    assert asyncio.run(_run())


def test_stop_spares_an_unrelated_group_that_reused_the_shell_pid() -> None:
    async def _run() -> int | None:
        shell = await asyncio.create_subprocess_shell("exit 0", start_new_session=True)
        await shell.wait()
        unrelated = await asyncio.create_subprocess_exec("sleep", "60", start_new_session=True)
        try:
            shell.pid = unrelated.pid
            await stop_process_group(shell)
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(unrelated.wait(), timeout=0.5)
            return unrelated.returncode
        finally:
            if unrelated.returncode is None:
                unrelated.kill()
                await unrelated.wait()

    assert asyncio.run(_run()) is None
