from __future__ import annotations

import asyncio
import json
import sys
from importlib.util import find_spec
from pathlib import Path
from typing import Any
from uuid import uuid4

from core_harness.types import ToolCall
from pydantic import Field

from coding_agent.tools.base import ToolArgsModel, WorkspaceTool
from core_harness import Tool

MAX_CALLS = 64
TIMEOUT = 60


class CodeModeArgs(ToolArgsModel):
    code: str = Field(min_length=1, max_length=64000)


class CodeModeTool(WorkspaceTool):
    name = "codemode"
    description = (
        "Run an async JavaScript function body in QuickJS. Batch independent reads with Promise.all, "
        "filter locally, then use text(value) or return for the final output. No Node, network or filesystem APIs. "
        "Use await tools.read_file({path:'README.md'}) etc. Same arguments as direct tools, activity inherited. "
        "Results are tool content, failures reject. Await every call. Earlier changes survive errors. "
        "64 calls, 60 seconds. Available methods on tools: "
    )
    args_model = CodeModeArgs

    def __init__(self, workspace: str | Path, tools: list[Tool]) -> None:
        super().__init__(workspace)
        self.names = [tool.name for tool in tools]
        self.description += ", ".join(self.names)

    async def execute(self, *, sink: Any, args: dict[str, Any]) -> str:
        validated = self.validate_args(**self.prepare_args(args))
        return await self.run(code=validated.code, activity=args["activity"])

    async def run(self, *, code: str, activity: dict[str, Any]) -> str:
        if find_spec("quickjs") is None:
            raise RuntimeError("Install symphony-code[codemode] to run JavaScript")
        worker = await asyncio.create_subprocess_exec(
            sys.executable, "-I", "-u", str(Path(__file__).with_name("codemode_worker.py")),
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            env={}, limit=1024 * 1024,
        )
        try:
            async with asyncio.timeout(TIMEOUT):
                return await self._exchange(worker, code, activity)
        except TimeoutError as exc:
            raise RuntimeError("Code Mode timed out") from exc
        finally:
            if worker.returncode is None:
                try:
                    worker.kill()
                except ProcessLookupError:
                    pass
            await worker.communicate()

    async def _exchange(self, worker: asyncio.subprocess.Process, code: str, activity: dict[str, Any]) -> str:
        try:
            from core_harness.tool_runner import current_nested_runner
        except ImportError as exc:
            raise RuntimeError("Upgrade symphony-harness to a version with nested tool support") from exc

        dispatch = current_nested_runner.get()
        assert worker.stdin and worker.stdout
        payload: Any = {"code": code, "names": self.names}
        remaining = MAX_CALLS
        while True:
            encoded = json.dumps(payload).encode()
            if len(encoded) > 16 * 1024 * 1024:
                raise ValueError("Code Mode batch exceeds 16 MiB. Request smaller results.")
            worker.stdin.write(encoded + b"\n")
            await worker.stdin.drain()
            line = await worker.stdout.readline()
            if not line:
                raise RuntimeError("Code Mode worker exited unexpectedly")
            message = json.loads(line)
            if "calls" not in message:
                output = message.get("output", "")
                if not isinstance(output, str):
                    raise ValueError("Expected text from Code Mode")
                if message.get("error") is not None:
                    raise ValueError(f"{output}\nScript error: {message['error']}".strip())
                return output
            batch = message["calls"]
            if not 0 < len(batch) <= remaining:
                raise ValueError("Code Mode call limit exceeded")
            remaining -= len(batch)
            calls = []
            for item in batch:
                name, args = item["name"], item["args"]
                if name not in self.names or not isinstance(args, dict):
                    raise ValueError("Invalid Code Mode tool call")
                calls.append(ToolCall(id=uuid4().hex, name=name, arguments={**args, "activity": activity}))
            results = await dispatch(calls)
            payload = [{"ok": result.status == "success", "value": result.content} for result in results]
