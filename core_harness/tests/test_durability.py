from __future__ import annotations

import asyncio
from typing import Any, Awaitable, Callable, List, Optional

import pytest
from core_ai.types import Message, StreamEvent

from core_harness import (
    Addon,
    CoreHarness,
    HarnessCancelled,
    HarnessConfig,
    HarnessLimitExceeded,
    InboxItem,
    Interrupt,
    MemoryPersistence,
    PersistenceAddon,
    SubagentAddon,
    Tool,
)

Turn = List[StreamEvent]


def text(value: str) -> Turn:
    return [StreamEvent(type="text_delta", delta=value), StreamEvent(type="done")]


def calls(*items: tuple[str, str], end: Optional[StreamEvent] = None) -> Turn:
    events = []
    for index, (name, arguments) in enumerate(items):
        events += [StreamEvent(type="toolcall_start", content_index=index, tool_call_id=f"c{index}", tool_name=name),
                   StreamEvent(type="toolcall_delta", content_index=index, delta=arguments)]
    return events + ([end] if end else []) + [StreamEvent(type="done")]


class Registry:
    def __init__(self, reply: Callable[[List[Message], int], Awaitable[Turn]]) -> None:
        self.reply = reply
        self.requests: List[List[Message]] = []

    async def stream(self, model: str, messages: List[Message], tools: Any = None, **_: Any) -> Any:
        self.requests.append([message.model_copy(deep=True) for message in messages])
        for event in await self.reply(messages, len(self.requests)):
            yield event


def script(*turns: Turn) -> Registry:
    async def reply(_: List[Message], count: int) -> Turn:
        return turns[count - 1]
    return Registry(reply)


def build(registry: Any, store: MemoryPersistence, tools: Any = (), config: Optional[dict] = None,
          addons: Any = ()) -> CoreHarness:
    return CoreHarness(registry=registry, model_id="fake:m", system_prompt="s", tools=list(tools), session_id="S",
                       config=HarnessConfig(context_compact_ratio=None, **(config or {})),
                       addons=[PersistenceAddon(store), *addons])


def results(messages: List[Message]) -> List[str]:
    return [str(message.content) for message in messages if message.role == "tool"]


def freeze(store: MemoryPersistence) -> MemoryPersistence:
    """What another process would find if this one were killed now."""
    copy = MemoryPersistence()
    copy.__dict__.update({name: value.copy() if hasattr(value, "copy") else value
                          for name, value in store.__dict__.items()})
    return copy


@pytest.mark.parametrize("parallel", [False, True])
def test_a_cancelled_round_keeps_finished_results_and_reports_the_rest(parallel: bool) -> None:
    async def scenario() -> None:
        stuck = asyncio.Event()

        async def quick() -> str:
            return "edited"

        async def slow() -> str:
            stuck.set()
            await asyncio.sleep(60)
            return "never"

        store, events = MemoryPersistence(), []
        harness = build(script(calls(("quick", "{}"), ("slow", "{}"), ("later", "{}")), text("ok")), store,
                        [Tool(quick, parallel=parallel), Tool(slow, parallel=parallel), Tool(quick, name="later")])
        harness.sink.subscribe(lambda kind, payload: events.append((kind, payload)))
        run = asyncio.create_task(harness.run("go"))
        await stuck.wait()
        harness.submit(Interrupt("esc"))
        with pytest.raises(HarnessCancelled):
            await run
        saved = results(await store.load_conversation(session_id="S"))
        assert saved[0] == "edited"
        assert "Interrupted before it finished" in saved[1]
        assert "Not run" in saved[2]
        ended = {payload["tool_call_id"]: payload["status"] for kind, payload in events
                 if kind == "tool_execution_completed"}
        assert ended == {"c0": "success", "c1": "cancelled"}
        await harness.run("again")
        assert results(harness.registry.requests[-1]) == saved

    asyncio.run(scenario())


def test_results_that_finish_out_of_order_are_saved_at_once_and_sent_in_call_order() -> None:
    async def scenario() -> None:
        release = asyncio.Event()
        store = MemoryPersistence()

        async def work(name: str) -> str:
            if name == "first":
                await release.wait()
            else:
                asyncio.get_running_loop().call_soon(asyncio.create_task, check())
            return name

        async def check() -> None:
            while results(await store.load_conversation(session_id="S")) != ["second"]:
                await asyncio.sleep(0)
            release.set()

        registry = script(calls(("work", '{"name":"first"}'), ("work", '{"name":"second"}')), text("ok"))
        await asyncio.wait_for(build(registry, store, [Tool(work, parallel=True)]).run("go"), 5)
        assert results(registry.requests[1]) == ["first", "second"]

    asyncio.run(scenario())


@pytest.mark.parametrize("replay_safe", [False, True])
def test_recover_continues_after_a_crash_mid_round(replay_safe: bool) -> None:
    async def scenario() -> None:
        runs: List[str] = []
        stuck = asyncio.Event()

        async def write() -> str:
            runs.append("write")
            return "wrote"

        async def look(block: bool = True) -> str:
            runs.append("look")
            if not stuck.is_set():
                stuck.set()
                await asyncio.sleep(60)
            return "seen"

        tools = [Tool(write), Tool(look, replay_safe=replay_safe)]
        store = MemoryPersistence()
        first = asyncio.create_task(build(script(calls(("write", "{}"), ("look", "{}"))), store, tools).run("go"))
        await stuck.wait()
        left = freeze(store)
        first.cancel()
        await asyncio.gather(first, return_exceptions=True)

        registry = script(text("finished"))
        result = await build(registry, left, tools).recover()
        assert result.output_text == "finished"
        assert runs == ["write", "look", "look"] if replay_safe else runs == ["write", "look"]
        seen = results(registry.requests[0])
        assert seen[0] == "wrote"
        assert (seen[1] == "seen") is replay_safe
        assert [m.content for m in registry.requests[0] if m.role == "user"] == ["go"]
        with pytest.raises(ValueError, match="no unfinished run"):
            await build(registry, left, tools).recover()

    asyncio.run(scenario())


def test_recover_gives_up_after_max_restarts() -> None:
    async def scenario() -> None:
        store = MemoryPersistence()
        hung = asyncio.Event()

        async def hang(_: List[Message], __: int) -> Turn:
            hung.set()
            await asyncio.sleep(60)
            return []

        async def die(start: Callable[[CoreHarness], Awaitable[Any]]) -> None:
            nonlocal store
            hung.clear()
            task = asyncio.create_task(start(build(Registry(hang), store, config={"max_restarts": 2})))
            await hung.wait()
            store = freeze(store)
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

        await die(lambda harness: harness.run("go"))
        await die(lambda harness: harness.recover())
        await die(lambda harness: harness.recover())
        with pytest.raises(HarnessLimitExceeded, match="Run stopped 3 times"):
            await build(Registry(hang), store, config={"max_restarts": 2}).recover()
        checkpoint = await store.load_checkpoint(session_id="S")
        assert checkpoint is not None and checkpoint.status != "running"

    asyncio.run(scenario())


@pytest.mark.parametrize("end", [StreamEvent(type="incomplete", incomplete_reason="max_output_tokens"), None])
def test_a_call_from_a_reply_that_was_cut_off_does_not_run(end: Optional[StreamEvent]) -> None:
    async def scenario() -> None:
        deployed: List[str] = []

        async def deploy(env: str) -> str:
            deployed.append(env)
            return "deployed"

        turn = calls(("deploy", '{"env":"production"}'), end=end)
        registry = script(turn if end else turn[:-1], text("ok"))
        await build(registry, MemoryPersistence(), [Tool(deploy)]).run("go")
        assert deployed == []
        assert "reply was cut off" in results(registry.requests[1])[0]

    asyncio.run(scenario())


def test_interrupt_goes_through_a_foreground_child() -> None:
    async def scenario() -> None:
        working = asyncio.Event()

        async def reply(messages: List[Message], count: int) -> Turn:
            if messages[-1].content == "child task":
                working.set()
                await asyncio.sleep(60)
            return calls(("spawn_agent", '{"prompt":"child task"}')) if count == 1 else text("carried on")

        registry = Registry(reply)
        harness = build(registry, MemoryPersistence(), addons=[SubagentAddon()])
        run = asyncio.create_task(harness.run("go"))
        await working.wait()
        assert harness.submit(Interrupt("esc"))
        with pytest.raises(HarnessCancelled, match="esc"):
            await asyncio.wait_for(run, 5)
        assert len(registry.requests) == 2

    asyncio.run(scenario())


def test_only_items_in_the_transcript_are_acknowledged() -> None:
    class Guard(Addon):
        name = "guard"

        async def check_input(self, **payload: Any) -> Optional[str]:
            return "no" if "BAD" in str(payload["content"]) else None

    async def scenario() -> None:
        store = MemoryPersistence()
        harness = build(script(text("a"), text("b")), store, addons=[Guard()])
        await harness.run("x")
        for content in ("good", "BAD", "after"):
            await harness.inbox.post(InboxItem(session_id="S", kind="user", origin="user", content=content, wake=False))
        with pytest.raises(Exception, match="no"):
            await harness.run("next")
        stats = await harness.inbox.stats()
        assert (stats.pending, stats.claimed, stats.delivered) == (1, 0, 2)
        await harness.run("go on")
        sent = [message.content for message in harness.registry.requests[-1] if message.role == "user"]
        assert sent.count("good") == 1 and sent.count("after") == 1 and "BAD" not in sent

    asyncio.run(scenario())


def test_a_message_that_arrives_on_the_last_turn_does_not_discard_the_answer() -> None:
    async def scenario() -> None:
        async def reply(_: List[Message], count: int) -> Turn:
            await harness.send("one more thing")
            return text("ANSWER")

        harness = build(Registry(reply), MemoryPersistence(), config={"max_turns": 1})
        assert (await harness.run("go")).output_text == "ANSWER"

    asyncio.run(scenario())


def test_a_child_at_its_limit_hands_back_what_it_wrote_and_can_be_continued() -> None:
    async def scenario() -> None:
        async def note() -> str:
            return "noted"

        async def reply(messages: List[Message], _: int) -> Turn:
            asked = [str(m.content) for m in messages if m.role == "user"]
            if asked[-1] == "dig":
                return [StreamEvent(type="text_delta", delta="FOUND IT"), *calls(("note", "{}"))]
            if asked[-1] == "finish":
                return text(f"recalls {asked[0]}")
            if len(messages) == 2:
                return calls(("spawn_agent", '{"prompt":"dig","background":true,"max_turns":1}'))
            return text("parent done")

        registry = Registry(reply)
        store = MemoryPersistence()
        harness = build(registry, store, [Tool(note)], addons=[SubagentAddon(background=True)])
        await harness.run("go")
        record = next(iter(harness.child_tasks.values()))
        await asyncio.wait_for(asyncio.gather(record.task), 5)
        assert record.status == "failed" and "FOUND IT" in record.output_text
        tool = harness.tools["message_agent"]
        assert await tool.execute(sink=harness.sink, args={"child_id": record.child_id, "message": "finish"}) \
            == "Child continued"
        await asyncio.wait_for(asyncio.gather(record.task), 5)
        assert (record.status, record.output_text) == ("completed", "recalls dig")

    asyncio.run(scenario())


def test_background_children_wait_for_a_free_slot() -> None:
    async def scenario() -> None:
        active = peak = 0

        async def reply(messages: List[Message], _: int) -> Turn:
            nonlocal active, peak
            if messages[1].content == "child":
                active += 1
                peak = max(peak, active)
                await asyncio.sleep(0.01)
                active -= 1
                return text("done")
            if len(messages) == 2:
                return calls(*[("spawn_agent", '{"prompt":"child"}')] * 6)
            return text("parent done")

        harness = build(Registry(reply), MemoryPersistence(), config={"max_background_children": 2},
                        addons=[SubagentAddon(background=True)])
        await harness.run("go")
        await asyncio.wait_for(asyncio.gather(*(record.task for record in harness.child_tasks.values())), 5)
        assert peak == 2
        assert {record.status for record in harness.child_tasks.values()} == {"completed"}

    asyncio.run(scenario())


def test_a_provider_error_in_the_parent_leaves_background_children_running() -> None:
    async def scenario() -> None:
        release = asyncio.Event()

        async def reply(messages: List[Message], _: int) -> Turn:
            if messages[1].content == "child":
                await release.wait()
                return text("done")
            if len(messages) == 2:
                return calls(("spawn_agent", '{"prompt":"child"}'))
            raise RuntimeError("provider down")

        harness = build(Registry(reply), MemoryPersistence(), addons=[SubagentAddon(background=True)])
        with pytest.raises(RuntimeError, match="provider down"):
            await harness.run("go")
        record = next(iter(harness.child_tasks.values()))
        assert record.status == "running"
        release.set()
        await asyncio.wait_for(asyncio.gather(record.task), 5)
        assert record.status == "completed"

    asyncio.run(scenario())


@pytest.mark.parametrize("recover", [True, False])
def test_background_children_come_back_after_a_crash(recover: bool) -> None:
    async def scenario() -> None:
        store, crashed = MemoryPersistence(), asyncio.Event()
        runs: List[str] = []

        async def probe() -> str:
            runs.append("probe")
            return "probed"

        async def before(messages: List[Message], _: int) -> Turn:
            if messages[1].content == "child":
                if len(messages) == 2:
                    return calls(("probe", "{}"))
                crashed.set()
                await asyncio.sleep(60)
            if len(messages) == 2:
                return calls(("spawn_agent", '{"prompt":"child"}'))
            await asyncio.sleep(60)
            return []

        def agent(registry: Registry, persistence: MemoryPersistence) -> CoreHarness:
            return CoreHarness(registry=registry, model_id="fake:m", system_prompt="s", session_id="S",
                               tools=[Tool(probe)],
                               config=HarnessConfig(context_compact_ratio=None, wait_for_background=True),
                               addons=[PersistenceAddon(persistence), SubagentAddon(background=True)])

        first = agent(Registry(before), store)
        task = asyncio.create_task(first.run("go"))
        await crashed.wait()
        while len(first.registry.requests) < 4:
            await asyncio.sleep(0)
        left = freeze(store)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

        async def after(messages: List[Message], _: int) -> Turn:
            if messages[1].content == "child":
                return text("CHILD FINDINGS")
            return text("final")

        second = agent(Registry(after), left)
        await asyncio.wait_for(second.recover() if recover else second.run("hello"), 5)
        [record] = second.child_tasks.values()
        assert runs == ["probe"]
        last = " ".join(str(message.content) for message in second.registry.requests[-1])
        if recover:
            assert record.status == "completed" and "CHILD FINDINGS" in last
        else:
            assert record.status == "interrupted" and "Use message_agent to continue it" in last

    asyncio.run(scenario())
