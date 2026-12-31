from __future__ import annotations

import asyncio
import json
import re
from types import SimpleNamespace
from typing import Any

import pytest
from core_ai.types import Message, ModelSettings, StreamEvent

from core_harness import (
    COMPACTED_CONTEXT_MARK,
    DEFAULT_SUMMARY_SYSTEM_PROMPT,
    SUMMARY_PROMPT,
    CompactionAddon,
    CoreHarness,
    HarnessConfig,
    HarnessState,
    InferenceCompactor,
    KeepSystemRecentCompactor,
    SubagentAddon,
    Tool,
    compaction_header,
    estimate_prompt_tokens,
    plan_keep_drop,
    render_dropped_turns,
)

LIMIT = 40_000
SECTIONS = ("Goal", "State", "Decisions", "Failed", "Next")


def is_summary_request(messages: list[Message]) -> bool:
    return str(messages[-1].content).startswith(SUMMARY_PROMPT)


class Registry:
    """Calls ``read`` for ``turns`` turns, then answers. ``summarize`` writes the summaries."""

    def __init__(self, turns: int = 0, summarize: Any = lambda request: "what happened before") -> None:
        self.turns, self.summarize = turns, summarize
        self.requests: list[dict[str, Any]] = []

    @property
    def summaries(self) -> list[dict[str, Any]]:
        return [request for request in self.requests if is_summary_request(request["messages"])]

    @property
    def replies(self) -> list[dict[str, Any]]:
        return [request for request in self.requests if not is_summary_request(request["messages"])]

    async def stream(self, model_id, messages, tools, **options):
        await asyncio.sleep(0)
        self.requests.append({"model_id": model_id, "messages": list(messages), "tools": tools, "options": options})
        if is_summary_request(messages):
            reply = self.summarize(messages)
            if isinstance(reply, Exception):
                raise reply
            events = [reply] if isinstance(reply, StreamEvent) else [StreamEvent(type="text_delta", delta=reply)]
        elif len(self.replies) <= self.turns:
            step = len(self.replies)
            events = [StreamEvent(type="toolcall_start", content_index=0, tool_call_id=f"t{step}", tool_name="read"),
                      StreamEvent(type="toolcall_delta", content_index=0, delta=json.dumps({"path": f"{step}.py"}))]
            if step == 3:
                events.insert(0, StreamEvent(type="text_delta", delta=" ".join(f"<{s} fact>" for s in SECTIONS)))
        else:
            events = [StreamEvent(type="text_delta", delta="done")]
        for event in events:
            yield event
        prompt = estimate_prompt_tokens(messages)
        yield StreamEvent(type="usage", prompt_tokens=prompt, completion_tokens=10, total_tokens=prompt + 10)
        yield StreamEvent(type="done")


def read(path: str) -> str:
    return f"{path}\n" + "x" * 8_000


def build(registry: Registry, *, limit: int = LIMIT, history: Any = None, addons: list[Any] | None = None,
          **options: Any) -> CoreHarness:
    config = HarnessConfig(max_turns=None, context_limits={"fake:m": limit}, **options.pop("config", {}))
    return CoreHarness(registry=registry, model_id="fake:m", system_prompt="system", config=config,  # type: ignore[arg-type]
                       tools=[Tool(read)], addons=addons or [CompactionAddon(history=history)], **options)


def test_summary_request_is_the_last_turn_plus_one_message() -> None:
    registry = Registry(turns=20)
    harness = build(registry, reasoning_effort="high", model_settings=ModelSettings(temperature=0.2, tool_choice="auto"))

    asyncio.run(harness.run("task"))

    assert registry.summaries
    first = registry.requests.index(registry.summaries[0])
    turn, summary = registry.requests[first - 1], registry.requests[first]
    sent = summary["messages"][:-1]
    assert sent[: len(turn["messages"])] == turn["messages"]
    assert [m.role for m in sent[len(turn["messages"]):]] == ["assistant", "tool"]
    for shared in ("model_id", "tools", "options"):
        assert summary[shared] == turn[shared]


def test_facts_and_user_messages_survive_ten_compactions() -> None:
    def careful(request: list[Message]) -> str:
        seen = "\n".join(str(message.content) for message in request[:-1])
        return "\n".join(f"## {name}\n{fact}{'.' * 600}" for name in SECTIONS
                         for fact in sorted(set(re.findall(rf"<{name} fact>", seen))))

    registry = Registry(turns=200, summarize=careful)
    harness = build(registry)

    async def go() -> None:
        run = asyncio.create_task(harness.run("the task"))
        while len(registry.replies) < 5:
            await asyncio.sleep(0)
        await harness.send("never touch billing/")
        await run

    asyncio.run(go())

    last = registry.replies[-1]["messages"]
    text = "\n".join(str(message.content) for message in last)
    assert len(registry.summaries) >= 10
    assert all(f"<{name} fact>" in text for name in SECTIONS)
    assert [m.content for m in last[:3]] == ["system", "the task", "never touch billing/"]
    assert sum(str(m.content).startswith(COMPACTED_CONTEXT_MARK) for m in last) == 1
    assert max(estimate_prompt_tokens(request["messages"]) for request in registry.replies) < LIMIT


def test_a_tool_call_instead_of_a_summary_is_not_run_and_asked_once_more() -> None:
    def reply(request: list[Message]) -> Any:
        if "not a summary" in str(request[-1].content):
            return "second try"
        return StreamEvent(type="toolcall_start", content_index=0, tool_call_id="stray", tool_name="read")

    registry = Registry(turns=18, summarize=reply)
    harness = build(registry)
    result = asyncio.run(harness.run("task"))

    assert len(registry.summaries) == 2
    assert any("second try" in str(message.content) for message in result.messages)
    assert "stray" not in {call.id for call in result.tool_calls}


def test_a_request_that_no_longer_fits_is_retried_with_a_shortened_transcript() -> None:
    def reply(request: list[Message]) -> Any:
        return RuntimeError("too long") if len(request) > 3 else "from the transcript"

    registry = Registry(turns=18, summarize=reply)
    result = asyncio.run(build(registry).run("task"))

    assert any("from the transcript" in str(message.content) for message in result.messages)
    system, transcript, _ = registry.summaries[-1]["messages"]
    assert system.content == "system" and 'assistant → read({"path": "1.py"})' in str(transcript.content)


def test_a_failed_summary_keeps_the_previous_one() -> None:
    replies = iter(["the first summary"])
    registry = Registry(turns=30, summarize=lambda request: next(replies, RuntimeError("provider down")))
    result = asyncio.run(build(registry).run("task"))

    summary = next(str(m.content) for m in result.messages if str(m.content).startswith(COMPACTED_CONTEXT_MARK))
    assert summary.count("the first summary") == 1
    assert "Tools used: read" in summary


def test_a_cut_off_summary_is_not_used() -> None:
    def reply(request: list[Message]) -> Any:
        return StreamEvent(type="incomplete", incomplete_reason="max_output_tokens") if len(request) > 3 else "whole"

    result = asyncio.run(build(Registry(turns=18, summarize=reply)).run("task"))
    assert any("<summary>\nwhole\n</summary>" in str(message.content) for message in result.messages)


def test_summary_calls_count_toward_usage_and_the_budget() -> None:
    registry = Registry(turns=20)
    harness = build(registry)
    result = asyncio.run(harness.run("task"))

    billed = sum(estimate_prompt_tokens(request["messages"]) + 10 for request in registry.requests)
    assert result.usage.total_tokens == harness.spent.total_tokens == billed
    usage = [event.payload for event in harness.sink.events if event.event_type == "usage"]
    assert sum(payload.get("purpose") == "summary" for payload in usage) == len(registry.summaries) > 0


def test_summary_says_where_history_is_and_what_is_still_running() -> None:
    harness = build(Registry(), history=lambda session_id: f"/sessions/{session_id}/messages.jsonl", session_id="s1")
    messages = [Message(role="system", content="s"), Message(role="user", content="task"),
                *(Message(role="assistant", content="a" * 400) for _ in range(8))]

    async def go() -> list[Message]:
        task = asyncio.create_task(asyncio.sleep(30))
        done = asyncio.create_task(asyncio.sleep(0))
        await done
        harness.child_tasks = {"c1": SimpleNamespace(child_id="c1", label="builder", task=task),
                               "c2": SimpleNamespace(child_id="c2", label="linter", task=done)}
        try:
            return await harness.state.compactor.compact(messages, turn=0, context_limit=1_000, tokens_used=900,
                                                         context_left=100)
        finally:
            task.cancel()

    summary = str(asyncio.run(go())[2].content)
    assert "/sessions/s1/messages.jsonl" in summary
    assert "builder (c1)" in summary and "linter" not in summary


def test_threshold_can_change_during_a_session_and_reaches_new_subagents() -> None:
    harness = build(Registry(), addons=[CompactionAddon(), SubagentAddon()])
    assert not harness.state.should_compact(LIMIT // 2, LIMIT)

    harness.set_compact_ratio(0.4)
    assert harness.state.should_compact(LIMIT // 2, LIMIT)
    assert harness.config.context_compact_ratio == 0.4

    harness.set_compact_ratio(None)
    assert not harness.state.should_compact(LIMIT, LIMIT)


def test_compaction_waits_until_the_context_has_grown_again() -> None:
    state = HarnessState(compactor=KeepSystemRecentCompactor(), context_compact_ratio=0.5)
    assert state.should_compact(50_000, 100_000)
    state.settled_tokens = 48_000
    assert not state.should_compact(55_000, 100_000)
    assert state.should_compact(60_500, 100_000)
    state.settled_tokens = 89_000
    assert state.should_compact(90_000, 100_000)


def test_manual_summary_uses_the_same_tools_as_a_turn() -> None:
    registry = Registry()
    harness = build(registry)

    assert asyncio.run(harness.ask([Message(role="system", content="system")], SUMMARY_PROMPT)) == "what happened before"
    assert registry.requests[0]["tools"] == harness.tool_schemas()


def test_supplied_compactor_replaces_the_default_and_reaches_children() -> None:
    class Custom:
        async def compact(self, messages, **_):
            return messages

    custom = Custom()
    parent = build(Registry(), addons=[CompactionAddon(custom), SubagentAddon()])

    assert parent.state.compactor is custom
    assert parent.find_addon(CompactionAddon).fork_for_child(parent)._supplied is custom


def test_compaction_addon_may_be_registered_after_construction() -> None:
    harness = CoreHarness(registry=Registry(), model_id="fake:m", system_prompt="s", config=HarnessConfig())  # type: ignore[arg-type]
    addon = CompactionAddon(prompt="custom prompt")
    harness.register_addon(addon)

    assert harness.state.compactor is addon.compactor
    assert isinstance(addon.compactor, InferenceCompactor) and addon.compactor.prompt == "custom prompt"


class SeparateRegistry(Registry):
    """Answers the separate summary request, which starts with its own system prompt."""

    async def stream(self, model_id, messages, tools, **options):
        if messages[0].content == "system":
            async for event in super().stream(model_id, messages, tools, **options):
                yield event
            return
        self.separate = [*getattr(self, "separate", []), {"model_id": model_id, "messages": messages, "tools": tools, **options}]
        yield StreamEvent(type="text_delta", delta=f"note {len(self.separate)}")
        yield StreamEvent(type="done")


def test_older_options_still_send_a_separate_request_to_the_chosen_model() -> None:
    registry = SeparateRegistry(turns=40)
    harness = build(registry, addons=[CompactionAddon(model_id="fake:cheap", max_output_tokens=1_000)])

    result = asyncio.run(harness.run("task"))

    first, second = registry.separate[:2]
    assert not registry.summaries
    assert (first["model_id"], first["max_output_tokens"], first["tools"]) == ("fake:cheap", 1_000, [])
    assert first["messages"][0].content == DEFAULT_SUMMARY_SYSTEM_PROMPT
    assert "note 1" in str(second["messages"][1].content)
    assert any(f"note {len(registry.separate)}\n" in str(message.content) for message in result.messages)


def test_each_older_option_is_passed_on_and_reaches_children() -> None:
    parent = build(Registry(), addons=[CompactionAddon(system_prompt="mine", max_transcript_chars=500), SubagentAddon()])
    child = parent.find_addon(CompactionAddon).fork_for_child(parent)

    compactor = parent.state.compactor
    assert (compactor.model_id, compactor.system_prompt, compactor.max_transcript_chars) == ("fake:m", "mine", 500)
    assert child.separate == {"system_prompt": "mine", "max_transcript_chars": 500}
    with pytest.raises(ValueError, match="system_prompt"):
        CompactionAddon(prompt="new", model_id="fake:cheap")


def test_older_compactor_call_still_works_and_a_failed_request_keeps_the_previous_summary() -> None:
    class Broken:
        async def stream(self, *args, **options):
            raise RuntimeError("down")
            yield

    summary = Message(role="user", content=f"{COMPACTED_CONTEXT_MARK}\n<summary>\nold notes\n</summary>")
    messages = [Message(role="user", content="task"), summary,
                *(Message(role="assistant", content=f"{index} " + "x" * 400) for index in range(40))]
    compactor = InferenceCompactor(registry=Broken(), model_id="fake:m", keep_recent_tools=4)  # type: ignore[arg-type]

    compacted = asyncio.run(compactor.compact(messages, turn=1, context_limit=8_000, tokens_used=6_000, context_left=2_000))

    assert len(compacted) == 6 and "old notes" in str(compacted[1].content)
    with pytest.raises(TypeError):
        InferenceCompactor(model_id="fake:m")


def test_a_compactor_written_for_the_older_plan_keeps_an_earlier_summary() -> None:
    summary = Message(role="user", content=f"{COMPACTED_CONTEXT_MARK}\nold notes")
    long = [Message(role="user", content="task"), summary, *(Message(role="assistant", content="x" * 400) for _ in range(9))]

    plan = plan_keep_drop(long, keep_recent_tools=2, context_limit=8_000)
    header = compaction_header(len(plan.dropped_messages), tokens=plan.dropped_tokens)
    assert plan.dropped_messages[0] is summary and "Dropped 8 earlier message(s)" in header[1]

    short = plan_keep_drop(long[:3], keep_recent_tools=2, context_limit=8_000)
    assert short.template_summary() is None
    assert short.assemble(short.template_summary()) == long[:3]


def test_ask_reads_the_conversation_without_changing_it() -> None:
    registry = Registry(summarize=lambda request: "a title")
    harness = build(registry)
    result = asyncio.run(harness.run("task"))
    before = list(result.messages)

    answer = asyncio.run(harness.ask(result.messages, SUMMARY_PROMPT))

    assert answer == "a title" and result.messages == before
    assert registry.requests[-1]["messages"][:-1] == before


def test_transcript_drops_the_middle_first_and_never_shortens_an_earlier_summary() -> None:
    summary = Message(role="user", content=f"{COMPACTED_CONTEXT_MARK}\n<summary>\n{'s' * 9_000}\n</summary>")
    turns = [[summary], *([Message(role="user", content=f"line {index} " + "x" * 40)] for index in range(400))]

    transcript = render_dropped_turns(turns, max_chars=20_000)

    assert "s" * 9_000 in transcript and "line 399 " in transcript
    assert len(transcript) < 20_100 and "lines omitted" in transcript
    assert "s" * 9_000 in render_dropped_turns(turns, max_chars=1_000)


@pytest.mark.parametrize("options", [{"keep_recent_tools": 0}, {"target_tokens": 0}])
def test_limits_must_be_positive(options: dict[str, int]) -> None:
    with pytest.raises(ValueError):
        KeepSystemRecentCompactor(**options)
