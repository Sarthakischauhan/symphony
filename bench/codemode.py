from __future__ import annotations

import argparse
import asyncio
import json
import math
import os
import statistics
import tempfile
import time
from pathlib import Path

from coding_agent.addons.approvals import ApprovalAddon
from coding_agent.config.config import ToolsConfig
from coding_agent.tools.toolset import build_tools
from core_ai.registry import ModelRegistry
from core_harness.addons import Addon
from core_harness.loop import _Run
from core_harness.tool_runner import run_tools
from core_harness.types import ToolCall

from core_harness import CoreHarness, EventSink, HarnessConfig

CASES = [
    ("constant", "42", "return 42", 42, 0),
    ("sum", "sum(i*i for i in range(10000))", "let s=0; for(let i=0;i<10000;i++) s+=i*i; return s", 333283335000, 0),
    (
        "one",
        'int("target" in await tools.read_file(path="0"))',
        'return Number((await tools.read_file({path:"0"})).includes("target"))',
        1,
        1,
    ),
    (
        "serial",
        """n = 0
for i in range(12):
    n += int("target" in await tools.read_file(path=str(i)))
n""",
        """let n=0;
for(let i=0;i<12;i++) n+=Number((await tools.read_file({path:String(i)})).includes("target"));
return n""",
        6,
        12,
    ),
    (
        "parallel",
        """import asyncio
files = await asyncio.gather(*[tools.read_file(path=str(i)) for i in range(12)])
sum("target" in f for f in files)""",
        """const files = await Promise.all(
    Array.from({length:12}, (_,i) => tools.read_file({path:String(i)})));
return files.filter(f=>f.includes("target")).length""",
        6,
        12,
    ),
]


class MemorySample(Addon):
    name = "memory_sample"

    def __init__(self):
        self.samples = []

    async def on_tool(self, *, tool_call, **kwargs):
        if tool_call.name != "read_file":
            return
        for path in Path("/proc").glob("[0-9]*/status"):
            try:
                fields = dict(line.split(":", 1) for line in path.read_text().splitlines())
            except (FileNotFoundError, PermissionError, ProcessLookupError):
                continue
            if int(fields["PPid"]) == os.getpid():
                self.samples.append(int(fields["VmRSS"].split()[0]) / 1024)


async def measure(path, engine, iterations):
    for i in range(12):
        (path / str(i)).write_text("x" * 15994 + ("target" if i % 2 == 0 else "absent"))
    sink = EventSink()
    tools = build_tools(path, config=ToolsConfig(codemode=True))
    mode = next(tool for tool in tools if tool.name == "codemode")
    assert ("Monty" if engine == "monty" else "QuickJS") in mode.description
    harness = CoreHarness(
        registry=ModelRegistry(),
        model_id="bench",
        system_prompt="",
        sink=sink,
        tools=tools,
        config=HarnessConfig(max_parallel_tool_calls=3),
        addons=[ApprovalAddon(path, sink, unattended=True)],
    )
    samples = {case[0]: [] for case in CASES}
    memory = MemorySample()
    for index in range(iterations + 3):
        if index == iterations + 2:
            harness.addons.append(memory)
        for label, python, js, expected, count in CASES:
            if index == iterations + 2 and label != "parallel":
                continue
            call = ToolCall(
                id=f"{label}-{index}",
                name="codemode",
                arguments={
                    "activity": {"verb": "Reading", "reason": "Benchmark"},
                    "code": python if engine == "monty" else js,
                },
            )
            run = _Run(harness, "bench")
            start = time.perf_counter_ns()
            await run_tools(run, [call])
            elapsed = (time.perf_counter_ns() - start) / 1e6
            assert call.result_status == "success", run.messages
            assert len(run.messages) == 1 and run.messages[0].content == str(expected), run.messages
            assert run.tools_started == count + 1
            if 2 <= index < iterations + 2:
                samples[label].append(elapsed)
    print(
        json.dumps(
            {
                "engine": engine,
                "iterations": iterations,
                "worker_rss_mib": max(memory.samples, default=None),
                "ms": {
                    key: {"p50": statistics.median(values), "p95": sorted(values)[math.ceil(0.95 * iterations) - 1]}
                    for key, values in samples.items()
                },
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("engine", choices=["monty", "quickjs"])
    parser.add_argument("--iterations", type=int, default=50)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as root:
        asyncio.run(measure(Path(root), args.engine, args.iterations))
