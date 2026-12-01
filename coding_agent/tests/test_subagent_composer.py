"""The subagent screen's composer: replies while the child runs, `f` forks once it has finished."""

import asyncio
from pathlib import Path

from gated_child import GatedChildRegistry, gated_agent, spawn_child

from coding_agent.tui.app import CodingAgentApp
from coding_agent.tui.commands.manager import BUSY_SWITCH_NOTICE, fork_session
from coding_agent.tui.composer import Composer, PromptInput
from coding_agent.tui.runtime.subagent import SubagentScreen
from coding_agent.tui.transcript import AssistantMessage, UserMessage
from coding_agent.tui.transcript.messages import Notice


async def _open_gated_child(app: CodingAgentApp, pilot, tmp_path: Path, registry: GatedChildRegistry):
    """Attach a real agent with one running child to an offline app, then open the child."""
    agent = gated_agent(tmp_path, registry, sink=app.sink)
    app._agent = agent
    app.session_id = agent.session_id
    child_id = await spawn_child(agent, registry)
    await pilot.pause()
    app.open_subagent(app._subagents[child_id])
    await pilot.pause()
    assert isinstance(app.screen, SubagentScreen)
    return agent, child_id


async def _wait_for(pilot, condition) -> None:
    for _ in range(200):
        if condition():
            return
        await pilot.pause(0.02)
    raise AssertionError("condition not reached")


def test_child_screen_reuses_main_composer_and_replies_while_running(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    app = CodingAgentApp(workspace=tmp_path)
    registry = GatedChildRegistry()

    async def run():
        async with app.run_test(size=(120, 40)) as pilot:
            agent, child_id = await _open_gated_child(app, pilot, tmp_path, registry)
            screen = app.screen
            main_composer = app.screen_stack[0].query_one("#composer")
            composer = screen.query_one("#composer")
            assert type(composer) is type(main_composer) is Composer
            prompt = screen.query_one("#prompt", PromptInput)
            assert prompt.menus is None
            assert app.screen_stack[0].query_one("#prompt", PromptInput).menus is app
            assert composer.display and prompt.has_focus
            assert "Enter sends" in str(screen.query_one("#child-back").render())
            # "q" and "f" are text here, not the screen's close and fork keys.
            await pilot.press(*"Focus on the queue")
            await pilot.press("enter")
            await pilot.pause()
            assert app.screen is screen
            assert agent.harness.child_tasks[child_id].child.drain_user_inputs() == ["Focus on the queue"]
            assert prompt.text == ""
            assert [m.message_text for m in screen.query(UserMessage)][-1] == "Focus on the queue"
            registry.release.set()
            await agent.harness.child_tasks[child_id].task

    asyncio.run(run())


def test_finished_child_hides_composer_and_f_forks_into_new_session(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    app = CodingAgentApp(workspace=tmp_path)
    registry = GatedChildRegistry()

    async def run():
        async with app.run_test(size=(120, 40)) as pilot:
            agent, child_id = await _open_gated_child(app, pilot, tmp_path, registry)
            screen = app.screen
            parent_session = agent.session_id
            registry.release.set()
            task = agent.harness.child_tasks[child_id].task
            await task
            await screen.refresh_thread()
            await pilot.pause()
            composer = screen.query_one("#composer")
            assert not composer.display
            assert not screen.query_one("#prompt", PromptInput).has_focus
            assert "F fork into a new conversation" in str(screen.query_one("#child-back").render())
            calls = registry.child_calls
            await pilot.press("enter")
            await pilot.pause()
            assert agent.harness.child_tasks[child_id].task is task
            assert registry.child_calls == calls
            assert agent.harness.child_tasks[child_id].child.drain_user_inputs() == []

            await pilot.press("f")
            await _wait_for(pilot, lambda: app.session_id != parent_session)
            assert not isinstance(app.screen, SubagentScreen)
            assert agent.session_id == app.session_id
            await _wait_for(pilot, lambda: "Child result" in [
                m.message_text for m in app.query(AssistantMessage)])
            assert [m.message_text for m in app.query(UserMessage)] == ["Child task"]
            assert any(f"Forked · {app.session_id[:8]}" in str(n.render()) for n in app.query(Notice))
            assert registry.child_calls == calls

    asyncio.run(run())


def _notices(app: CodingAgentApp) -> list[str]:
    return [str(notice.render()) for notice in app.query(Notice)]


def test_f_on_a_finished_child_is_refused_while_a_turn_runs(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    app = CodingAgentApp(workspace=tmp_path)
    registry = GatedChildRegistry()

    async def run():
        async with app.run_test(size=(120, 40)) as pilot:
            agent, child_id = await _open_gated_child(app, pilot, tmp_path, registry)
            screen = app.screen
            registry.release.set()
            await agent.harness.child_tasks[child_id].task
            await screen.refresh_thread()
            store = agent.session_store
            before = [summary.session_id for summary in await store.list_sessions()]
            parent_session = agent.session_id
            app._busy = True
            await pilot.press("f")
            await _wait_for(pilot, lambda: any(BUSY_SWITCH_NOTICE in text for text in _notices(app)))
            assert app.session_id == parent_session
            assert [summary.session_id for summary in await store.list_sessions()] == before
            app._busy = False

    asyncio.run(run())


def test_slash_fork_is_refused_while_a_turn_runs_and_holds_busy_while_forking(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    app = CodingAgentApp(workspace=tmp_path)
    registry = GatedChildRegistry()

    async def run():
        async with app.run_test(size=(120, 40)) as pilot:
            agent = gated_agent(tmp_path, registry, sink=app.sink)
            app._agent = agent
            app.session_id = agent.session_id
            await agent.run("Parent task")
            store = agent.session_store
            parent_session = agent.session_id
            before = [summary.session_id for summary in await store.list_sessions()]

            app._busy = True
            await fork_session(app)
            assert any(BUSY_SWITCH_NOTICE in text for text in _notices(app))
            assert [summary.session_id for summary in await store.list_sessions()] == before
            app._busy = False

            # A message sent while the fork is written is queued, not started,
            # and the fork is opened.
            fork_session_call = store.fork_session
            busy_during_fork = []

            async def fork_and_watch(session_id, checkpoint_id=None):
                busy_during_fork.append(app._busy)
                prompt = app.query_one("#prompt", PromptInput)
                prompt.load_text("Follow up")
                prompt.action_submit()
                await pilot.pause()
                return await fork_session_call(session_id, checkpoint_id)

            monkeypatch.setattr(store, "fork_session", fork_and_watch)
            await fork_session(app)
            assert busy_during_fork == [True]
            assert [turn.text for turn in app._queued_turns] == ["Follow up"]
            assert all(message.message_text != "Follow up" for message in app.query(UserMessage))
            assert app.session_id != parent_session and not app._busy
            assert any(f"Forked · {app.session_id[:8]}" in text for text in _notices(app))

    asyncio.run(run())
