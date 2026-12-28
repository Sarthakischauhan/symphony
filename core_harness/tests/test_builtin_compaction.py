from __future__ import annotations

import asyncio

from core_ai.types import Message, StreamEvent

from core_harness import (
    COMPACTED_CONTEXT_MARK,
    DEFAULT_SUMMARY_SYSTEM_PROMPT,
    CompactionAddon,
    CoreHarness,
    HarnessConfig,
    InferenceCompactor,
    SubagentAddon,
)


class Registry:
    def __init__(self) -> None:
        self.requests: list[list[Message]] = []

    async def stream(self, model_id, messages, tools, **options):
        self.requests.append(list(messages))
        summarizing = messages[0].content == DEFAULT_SUMMARY_SYSTEM_PROMPT
        yield StreamEvent(type="text_delta", delta="what happened before" if summarizing else "done")
        yield StreamEvent(type="done")


class Custom:
    async def compact(self, messages, **_):
        return messages


def _harness(registry: Registry, **kwargs) -> CoreHarness:
    config = HarnessConfig(context_limits={"fake:m": 100}, compaction_keep_recent_tools=1)
    return CoreHarness(registry=registry, model_id="fake:m", system_prompt="system", config=config, **kwargs)


def test_default_harness_summarizes_with_the_model() -> None:
    registry = Registry()
    history = [Message(role=role, content=f"{role} {index} " + "x" * 200)
               for index in range(3) for role in ("user", "assistant")]

    asyncio.run(_harness(registry).run("next", conversation=history))

    sent = [str(message.content) for message in registry.requests[-1]]
    assert any(text.startswith(COMPACTED_CONTEXT_MARK) and "what happened before" in text for text in sent)


def test_supplied_compactor_replaces_the_default_and_reaches_children() -> None:
    custom = Custom()
    parent = _harness(Registry(), addons=[CompactionAddon(custom), SubagentAddon()])

    child = parent.find_addon(CompactionAddon).fork_for_child(parent)

    assert parent.state.compactor is custom
    assert child._supplied is custom


def test_compaction_addon_may_be_registered_after_construction() -> None:
    harness = _harness(Registry())
    addon = CompactionAddon(max_output_tokens=5)

    harness.register_addon(addon)

    assert harness.state.compactor is addon.compactor
    assert isinstance(addon.compactor, InferenceCompactor)
    assert addon.compactor.max_output_tokens == 5
