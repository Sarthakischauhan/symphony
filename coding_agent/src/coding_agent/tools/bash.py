"""Run a shell command inside the workspace without blocking the event loop."""

from __future__ import annotations

import asyncio
import codecs
import contextlib
from types import TracebackType
from typing import TYPE_CHECKING, Literal

from pydantic import Field

from coding_agent.config.config import BashConfig
from coding_agent.sandbox.executor import Executor, Stream, decode_capped
from coding_agent.tools.base import ToolArgsModel, WorkspaceTool
from core_harness import EventSink, current_tool_call_id

if TYPE_CHECKING:
    from coding_agent.tools.bash_jobs import BashJobs

DEFAULT_BASH_CONFIG = BashConfig()
# Live output for UIs (the TUI's running Bash card shows its tail). Chunks are
# coalesced so a chatty command costs at most one event per interval.
OUTPUT_EVENT = "tool_execution_output"
OUTPUT_FLUSH_SECONDS = 0.1
# Most characters sent per event. A UI shows a tail, so when a burst exceeds
# this only its newest lines are sent; the tool result is not affected.
OUTPUT_EVENT_CHARS = 4096


class CommandFailed(RuntimeError):
    """A command exited non-zero. The harness reports any raised error as ``status="error"``.

    The message keeps the ``exit=N`` line and the output the model reads; hosts take
    the exit code from :attr:`BashTool.exit_codes`, never from this text.
    """

    def __init__(self, exit_code: int, output: str) -> None:
        self.exit_code = exit_code
        super().__init__(f"exit={exit_code}\n{output}".rstrip() if output else f"exit={exit_code}")


class BashArgs(ToolArgsModel):
    command: str = Field(
        default="",
        description=(
            "Required for action=run. One shell command line, run from the working "
            "directory. Pipelines, &&, loops, and heredoc scripts are fine, e.g. "
            "'uv run pytest tests/test_api.py -q 2>&1 | tail -20' or 'git diff --stat'. "
            "Pipe noisy output through tail, head, or grep."
        ),
    )
    timeout: int = Field(
        default=DEFAULT_BASH_CONFIG.default_timeout_seconds,
        ge=1,
        description=(
            "Seconds to wait before the whole process group is killed. Raise it for slow "
            "commands up to the maximum; use background=true for anything longer."
        ),
    )
    background: bool = Field(
        default=False,
        description=(
            "Set true for long builds or test suites. The call returns a job id and log "
            "path at once; the job's status and output tail are delivered after it exits "
            "as on_close says. Do not poll."
        ),
    )
    on_close: Literal["notify", "wake"] = Field(
        default="notify",
        description=(
            "Background runs only. notify: the exit status and output tail reach you with "
            "your next turn, without starting one. wake: when the job exits, the session "
            "continues automatically so you can act on the result, even after you have "
            "answered. Choose wake when the result needs follow-up, such as a build or test "
            "run you must check. Never choose wake for a server or watcher meant to keep running."
        ),
    )
    action: Literal["run", "output", "stop"] = Field(
        default="run",
        description=(
            "run: run command (default). output: show the latest log output of the "
            "background job job_id. stop: kill the background job job_id."
        ),
    )
    job_id: str = Field(default="", description=(
        "Background job id returned by a background run. Required for action=output and action=stop."))


class BashTool(WorkspaceTool):
    name = "bash"
    sandbox_ready = True
    description = (
        "Run one shell command in a new process with cwd set to the working directory. "
        "Use it for tests, builds, linters, git, package managers, and other programs. "
        "Do not use it to read, find, or edit files: use read_file, search, patch, and "
        "write_file instead of cat, grep, find, sed, or heredocs. "
        "Nothing persists between calls: cd and export die with the process, so chain "
        "with && or repeat the prefix. Use && when the next command needs the previous "
        "one to succeed, ; when it should run anyway, and a pipe to filter. Do not "
        "separate commands with newlines. "
        "stdout and stderr come back together. A non-zero exit is a tool error starting "
        "with exit=N and includes the output. Output is capped at about 32 KB, keeping "
        "the end, so filter noisy commands. timeout is seconds and kills the process "
        "group. For a long build or test suite set background=true; do not append &. "
        "Its result is delivered after it exits as on_close says; do not poll. "
        "Commands may need user approval; a denied command returns an error."
    )
    args_model = BashArgs

    def __init__(
        self, workspace: str | Executor, *, config: BashConfig = DEFAULT_BASH_CONFIG, jobs: BashJobs | None = None
    ) -> None:
        self.config = config
        self.jobs = jobs
        # Exit status per finished foreground run, keyed by tool_call_id. Hosts
        # read (and pop) it when the call's tool_execution_completed arrives.
        self.exit_codes: dict[str, int] = {}
        super().__init__(workspace)
        timeout_schema = self.parameters["properties"]["timeout"]
        timeout_schema["default"] = config.default_timeout_seconds
        timeout_schema["maximum"] = config.max_timeout_seconds

    def prepare_args(self, args: dict[str, object]) -> dict[str, object]:
        prepared = super().prepare_args(args)
        prepared.setdefault("timeout", self.config.default_timeout_seconds)
        return prepared

    async def run(
        self,
        command: str,
        timeout: int,
        background: bool = False,
        action: str = "run",
        job_id: str = "",
        on_close: str = "notify",
        sink: EventSink | None = None,
    ) -> str:
        if background or action != "run":
            return await self.run_job(command, action, job_id, on_close)
        if not isinstance(command, str) or not command.strip():
            return "error: command must be a non-empty string"
        timeout = min(max(int(timeout), 1), self.config.max_timeout_seconds)

        tool_call_id = current_tool_call_id.get()
        live = OutputStream(sink, tool_call_id) if sink is not None and tool_call_id else None
        try:
            async with contextlib.AsyncExitStack() as stack:
                if live is not None:
                    await stack.enter_async_context(live)
                result = await self.executor.run(
                    command,
                    self.workspace,
                    timeout,
                    live.feed if live is not None else None,
                    max_output_bytes=self.config.max_output_bytes,
                )
        except OSError as exc:
            return f"error: failed to run command: {exc}"

        text = decode_capped(result.output, result.truncated, self.config.max_output_bytes)
        if result.timed_out:
            prefix = f"timed out after {timeout}s"
            return f"{prefix}\n{text}".rstrip() if text else prefix
        if result.exit_code is not None and tool_call_id:
            self.exit_codes[tool_call_id] = result.exit_code
        if result.exit_code not in (0, None):
            raise CommandFailed(result.exit_code, text)
        return text or "(no output)"

    async def run_job(self, command: str, action: str, job_id: str, on_close: str = "notify") -> str:
        if self.jobs is None:
            return "error: background jobs are not available here"
        if action == "run":
            if not command.strip():
                return "error: command must be a non-empty string"
            return await self.jobs.start(command, self.workspace, on_close=on_close)
        if not job_id:
            return f"error: job_id is required for action={action}"
        if action == "output":
            return await self.jobs.output(job_id, self.config.max_output_bytes)
        return await self.jobs.stop(job_id)


class OutputStream:
    """Send a running command's output to the sink as ``tool_execution_output``.

    ``feed`` only buffers; while the context is open a pump task emits the
    buffer every ``OUTPUT_FLUSH_SECONDS``, and leaving the context normally
    (exit or timeout) sends what is left. A cancelled command sends nothing
    more. Payload: ``tool_call_id``, ``tool_name``, the text ``delta`` and its
    ``stream`` (``stdout`` or ``stderr``); one event per run of same-stream text.
    """

    def __init__(self, sink: EventSink, tool_call_id: str) -> None:
        self.sink = sink
        self.tool_call_id = tool_call_id
        self.decoders: dict[Stream, codecs.IncrementalDecoder] = {
            "stdout": codecs.getincrementaldecoder("utf-8")(errors="replace"),
            "stderr": codecs.getincrementaldecoder("utf-8")(errors="replace"),
        }
        self.pending: list[tuple[Stream, str]] = []
        self.at_line_start = True
        self.pump: asyncio.Task[None] | None = None

    def feed(self, data: bytes, stream: Stream = "stdout") -> None:
        text = self.decoders[stream].decode(data)
        if not text:
            return
        if self.pending and self.pending[-1][0] == stream:
            self.pending[-1] = (stream, self.pending[-1][1] + text)
        else:
            self.pending.append((stream, text))

    async def flush(self) -> None:
        pending, self.pending = self.pending, []
        for stream, delta in pending:
            await self.send(stream, delta)

    async def send(self, stream: Stream, delta: str) -> None:
        if len(delta) > OUTPUT_EVENT_CHARS:
            # Keep the newest whole lines; restart the line the UI had open.
            start = len(delta) - OUTPUT_EVENT_CHARS
            newline = delta.find("\n", start)
            delta = delta[newline + 1 :] if 0 <= newline < len(delta) - 1 else delta[start:]
            if not self.at_line_start:
                delta = "\n" + delta
        if not delta:
            return
        self.at_line_start = delta.endswith("\n")
        await self.sink.emit(
            OUTPUT_EVENT,
            {"tool_call_id": self.tool_call_id, "tool_name": BashTool.name, "delta": delta, "stream": stream},
        )

    async def run_pump(self) -> None:
        while True:
            await asyncio.sleep(OUTPUT_FLUSH_SECONDS)
            await self.flush()

    async def __aenter__(self) -> OutputStream:
        self.pump = asyncio.create_task(self.run_pump())
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        if self.pump is not None:
            self.pump.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self.pump
        if exc_type is None:
            for stream, decoder in self.decoders.items():
                tail = decoder.decode(b"", final=True)
                if tail:
                    self.pending.append((stream, tail))
            await self.flush()
