from __future__ import annotations

import asyncio

import pytest
from core_ai.types import StreamEvent

from core_harness import CoreHarness, HarnessConfig, MemoryPersistence, PersistenceAddon, Tool


class Registry:
    def __init__(self) -> None:
        self.requests: list[list] = []

    async def stream(self, model_id, messages, tools):
        self.requests.append(list(messages))
        if len(self.requests) == 1:
            for index, name in enumerate(("read", "delete")):
                yield StreamEvent(type="toolcall_start", content_index=index, tool_call_id=name, tool_name=name)
        else:
            yield StreamEvent(type="text_delta", delta="ok")
        yield StreamEvent(type="done")


def _harness(registry: Registry, store: MemoryPersistence, ran: list[str]) -> CoreHarness:
    tools = [Tool(lambda: ran.append("read") or "read", name="read"),
             Tool(lambda: ran.append("delete") or "deleted", name="delete", requires_approval=True)]
    return CoreHarness(registry=registry, model_id="fake:m", system_prompt="s", config=HarnessConfig(),
                       tools=tools, addons=[PersistenceAddon(store)])


def _results(messages) -> dict[str, str]:
    return {message.tool_call_id: message.content for message in messages if message.role == "tool"}


@pytest.mark.parametrize(("decision", "expected", "ran_after"), [
    (True, "deleted", ["read", "delete"]),
    ("Not today", "[tool:error] PermissionError: The user denied this call. Not today", ["read"]),
])
def test_a_paused_run_resumes_in_another_harness(decision, expected, ran_after) -> None:
    registry, store, ran = Registry(), MemoryPersistence(), []

    paused = asyncio.run(_harness(registry, store, ran).run("go", session_id="s1"))

    assert paused.stop_reason == "approval_required" and [call.id for call in paused.approvals] == ["delete"]
    assert ran == []
    other = _harness(registry, store, ran)
    with pytest.raises(ValueError, match="missing approval decision for: delete"):
        asyncio.run(other.resume({}, session_id="s1"))
    result = asyncio.run(other.resume({"delete": decision}, session_id="s1"))

    assert ran == ran_after and result.output_text == "ok"
    assert _results(registry.requests[1]) == {"read": "read", "delete": expected}
    with pytest.raises(ValueError, match="not waiting"):
        asyncio.run(other.resume({}, session_id="s1"))


def test_new_input_abandons_the_waiting_calls_without_rewriting_history() -> None:
    registry, ran = Registry(), []
    harness = _harness(registry, MemoryPersistence(), ran)

    asyncio.run(harness.run("go"))
    asyncio.run(harness.run("never mind"))

    assert ran == []
    assert registry.requests[1][: len(registry.requests[0])] == registry.requests[0]
    assert set(_results(registry.requests[1])) == {"read", "delete"}
    assert registry.requests[1][-1].content == "never mind"
