"""Run with the checkout's Python and installed workspace packages."""

import argparse
import asyncio
import json
import random
import statistics

from coding_agent.addons.compaction.addon import AiCompactionAddon
from coding_agent.addons.compaction.prompts import COMPACTION_SYSTEM_PROMPT
from core_ai.types import StreamEvent

from core_harness import ContextHeapAddon, CoreHarness, HarnessConfig, Tool, estimate_prompt_tokens

LIMIT = 200_000
CACHED_PRICE = 0.1
WORKLOADS = {
    "mixed": {"read_file": (0.40, 2_000, 30_000), "bash": (0.25, 500, 40_000),
              "search": (0.20, 800, 8_000), "patch": (0.15, 150, 600)},
    "heavy": {"read_file": (0.45, 8_000, 32_000), "bash": (0.40, 4_000, 40_000),
              "search": (0.10, 2_000, 8_000), "patch": (0.05, 150, 600)},
    "light": {"read_file": (0.40, 300, 1_800), "bash": (0.25, 200, 1_500),
              "search": (0.20, 200, 1_200), "patch": (0.15, 150, 600)},
}
TOOLS = WORKLOADS["mixed"]
STRATEGIES = {
    "main (summary at 80%)": dict(heap=False, harness=dict(context_compact_ratio=0.8, context_offload_ratio=None)),
    "summary at 40%": dict(heap=True, harness=dict(context_compact_ratio=0.4, context_offload_ratio=None,
                                                   context_reserve_tokens=16_000, context_growth_turns=3)),
    "offload 40%→15% + summary 80%": dict(heap=True, harness=dict(
        context_compact_ratio=0.8, context_reserve_tokens=16_000, context_growth_turns=3,
        context_offload_ratio=0.4, context_offload_target_ratio=0.15, context_offload_keep_recent=8,
        context_offload_ceiling_tokens=128_000)),
}


def workload(turns, seed, tools=None):
    tools = tools or TOOLS
    rng = random.Random(seed)
    names, weights = zip(*((name, spec[0]) for name, spec in tools.items()))
    plan = []
    for turn in range(turns):
        name = rng.choices(names, weights)[0]
        low, high = tools[name][1:]
        size = int(rng.triangular(low, high, low + (high - low) / 5))
        plan.append((name, f"src/module_{rng.randrange(60)}.py", size, f"turn {turn}: next step " * 6))
    return plan


class Registry:
    def __init__(self, plan):
        self.plan, self.step = plan, 0
        self.requests, self.summary_inputs = [], []

    async def stream(self, model_id, messages, tools, **kwargs):
        if messages and messages[0].content == COMPACTION_SYSTEM_PROMPT:
            self.summary_inputs.append(estimate_prompt_tokens(messages))
            yield StreamEvent(type="text_delta", delta="- Goal: finish the refactor\n- State: tests partly green " * 8)
            yield StreamEvent(type="done")
            return
        self.requests.append([message.model_dump_json() for message in messages])
        prompt = estimate_prompt_tokens(messages)
        if self.step < len(self.plan):
            name, path, _, text = self.plan[self.step]
            yield StreamEvent(type="text_delta", delta=text)
            yield StreamEvent(type="toolcall_start", content_index=0, tool_call_id=f"c{self.step}", tool_name=name)
            yield StreamEvent(type="toolcall_delta", content_index=0, delta=json.dumps({"path": path}))
        else:
            yield StreamEvent(type="text_delta", delta="done")
        self.step += 1
        yield StreamEvent(type="usage", prompt_tokens=prompt, completion_tokens=50, total_tokens=prompt + 50)
        yield StreamEvent(type="done")


def tools_for(plan, registry):
    def make(name):
        def tool(path: str) -> str:
            size = plan[registry.step - 1][2]
            line = f"{path}: line {registry.step} " + "x" * 40 + "\n"
            return (line * (size // len(line) + 1))[:size]
        tool.__name__ = name
        return Tool(tool)
    return [make(name) for name in TOOLS]


def score(registry):
    sizes = [[len(item) // 4 for item in request] for request in registry.requests]
    total = cached = 0
    for previous, current, size in zip([None, *registry.requests], registry.requests, sizes):
        total += sum(size)
        if previous is not None:
            prefix = 0
            for old, new in zip(previous, current):
                if old != new:
                    break
                prefix += 1
            cached += sum(size[:prefix])
    contexts = [sum(size) for size in sizes]
    summary_in = sum(registry.summary_inputs)
    return {
        "input_tokens": total, "uncached_tokens": total - cached + summary_in, "cache_hit": cached / total,
        "cost": total - cached + summary_in + CACHED_PRICE * cached,
        "summaries": len(registry.summary_inputs), "peak_context": max(contexts),
        "mean_context": statistics.fmean(contexts),
    }


async def run(strategy, plan):
    registry = Registry(plan)
    addons = [AiCompactionAddon(keep_recent_tools=32, target_tokens=80_000, model_id="fake:bench")]
    if strategy["heap"]:
        addons.append(ContextHeapAddon())
    harness = CoreHarness(
        registry=registry, model_id="fake:bench", system_prompt="You are a coding agent.",
        config=HarnessConfig(max_turns=None, context_limits={"fake:bench": LIMIT}, tool_result_max_chars=32_000,
                             compaction_keep_recent_tools=32, context_target_tokens=80_000, **strategy["harness"]),
        tools=tools_for(plan, registry), addons=addons,
    )
    harness.sink.emit = _quiet
    await harness.run("Refactor the parser package and keep the tests green.")
    return score(registry), registry


async def _quiet(*args, **kwargs):
    return None


def sweep():
    grid = {}
    for trigger in (0.3, 0.4, 0.5):
        for target in (0.1, 0.15, 0.2, 0.25):
            for keep in (4, 8, 16):
                if target < trigger:
                    grid[f"offload {trigger:.0%}→{target:.0%} keep {keep}"] = dict(heap=True, harness=dict(
                        context_compact_ratio=0.8, context_reserve_tokens=16_000, context_growth_turns=3,
                        context_offload_ratio=trigger, context_offload_target_ratio=target,
                        context_offload_keep_recent=keep))
    for ceiling in (100_000, 128_000, 160_000, 200_000):
        grid[f"offload 40%→15% ceiling {ceiling // 1000}k"] = dict(heap=True, harness=dict(
            context_compact_ratio=0.8, context_reserve_tokens=16_000, context_growth_turns=3,
            context_offload_ratio=0.4, context_offload_target_ratio=0.15, context_offload_ceiling_tokens=ceiling))
    return {**STRATEGIES, **grid}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--turns", type=int, default=200)
    parser.add_argument("--seeds", type=int, default=5)
    parser.add_argument("--sweep", action="store_true")
    parser.add_argument("--workload", choices=sorted(WORKLOADS), default="mixed")
    parser.add_argument("--limit", type=int, default=LIMIT)
    parser.add_argument("--only", default="")
    args = parser.parse_args()
    globals()["LIMIT"] = args.limit
    strategies = sweep() if args.sweep else STRATEGIES
    strategies = {name: spec for name, spec in strategies.items() if args.only in name or name in STRATEGIES}
    for name, strategy in strategies.items():
        results = [asyncio.run(run(strategy, workload(args.turns, seed, WORKLOADS[args.workload])))[0] for seed in range(args.seeds)]
        mean = {key: statistics.fmean(result[key] for result in results) for key in results[0]}
        print(f"{name:32} cost {mean['cost'] / 1e6:5.2f}M  uncached {mean['uncached_tokens'] / 1e6:6.2f}M  input {mean['input_tokens'] / 1e6:6.2f}M  "
              f"cache {mean['cache_hit']:5.1%}  summaries {mean['summaries']:4.1f}  "
              f"peak {mean['peak_context'] / 1e3:5.0f}k  mean {mean['mean_context'] / 1e3:5.0f}k")


if __name__ == "__main__":
    main()
