"""One core-server process for test_durable_runs: a scripted model and tools that log what they really did."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from typing import Any, List

import uvicorn
from core_ai.types import Message, StreamEvent
from core_server.runs.backend import RunExecutor
from run_storages import open_storage

from core_harness import Tool
from core_server import DurableRunBackend, ServerConfig, create_app


class ReviewScript:
    """Build, then deploy, then ask for a review, then publish once the review arrives."""

    async def stream(self, model: str, messages: List[Message], tools: Any = None, **_: Any) -> Any:
        text = "\n".join(str(message.content) for message in messages)
        results = [message for message in messages if message.role == "tool"]
        if "[signal received: review]" in text:
            step = "publish" if "ran publish" not in text else ""
        else:
            step = ["build", "deploy", "wait_for_signal", ""][min(len(results), 3)]
        if step:
            arguments = '{"name":"review"}' if step == "wait_for_signal" else "{}"
            yield StreamEvent(type="toolcall_start", tool_call_id=f"{step}-{len(messages)}", tool_name=step)
            yield StreamEvent(type="toolcall_delta", delta=arguments)
        else:
            yield StreamEvent(type="text_delta", delta="published" if "ran publish" in text else "waiting for review")
        yield StreamEvent(type="done")


def main(database: str, log: str, port: int, hang: bool) -> None:
    def record(line: str) -> None:
        with Path(log).open("a") as file:
            file.write(line + "\n")

    async def build() -> str:
        record("build")
        return "ran build"

    async def deploy() -> str:
        record("deploy")
        if hang:
            await asyncio.sleep(120)
        return "ran deploy"

    async def publish() -> str:
        record("publish")
        return "ran publish"

    config = ServerConfig(registry=ReviewScript(), model_id="fake:m",  # type: ignore[arg-type]
                          tools=[Tool(build), Tool(deploy), Tool(publish)])
    backend = DurableRunBackend(RunExecutor(config), open_storage(Path(database)), lease_seconds=1.0, poll_seconds=0.05)
    uvicorn.run(create_app(config, run_backend=backend), port=port, log_level="warning")


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2], int(sys.argv[3]), sys.argv[4] == "hang")
