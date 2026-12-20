from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from coding_agent.addons.persistence.jsonl import JsonlPersistence
from coding_agent.addons.persistence.threads import find_thread, list_threads, thread_handle
from coding_agent.agent import CodingAgent
from coding_agent.protocols.requests import session_summaries
from coding_agent.tools.read_thread import PAGE_CHARS, ReadThreadTool
from coding_agent.tools.toolset import build_tools
from coding_agent.tui.app import CodingAgentApp
from coding_agent.tui.composer.menu import SlashMenu
from coding_agent.tui.screens.threads import active_thread_mention, complete_thread_mention
from coding_agent.tui.tools import tool_detail, tool_label
from core_ai.types import Message
from scripted_registry import ScriptedRegistry

LOGIN = "1a2b3c4d-0000-4000-8000-000000000001"
DOCS = "5e6f7a8b-0000-4000-8000-000000000002"


def _store(root: Path, client: str = "") -> JsonlPersistence:
    store = JsonlPersistence(root)
    store.client = client
    return store


def _save(store: JsonlPersistence, session_id: str, *messages: Message) -> None:
    asyncio.run(store.save_conversation(session_id=session_id, messages=list(messages)))


def _login_thread(store: JsonlPersistence) -> None:
    _save(
        store,
        LOGIN,
        Message(role="system", content="secret system prompt"),
        Message(role="user", content="Fix login redirect"),
        Message(
            role="assistant",
            content="Looking at auth.",
            tool_calls=[{"id": "c1", "function": {"name": "read_file", "arguments": '{"path": "auth.py"}'}}],
        ),
        Message(role="tool", content="x" * 5_000, tool_call_id="c1"),
        Message(role="assistant", content="The cookie expired before the redirect."),
    )


def test_handles_are_readable_and_keep_the_session_id_prefix() -> None:
    assert thread_handle(LOGIN, "Fix login\nredirect!") == "fix-login-redirect-1a2b3c4d"
    assert thread_handle(LOGIN, "लॉगिन ठीक करो").endswith("-1a2b3c4d")
    assert thread_handle(LOGIN, "?!") == "thread-1a2b3c4d"


def test_find_thread_resolves_handles_and_ids_and_rejects_the_rest(tmp_path: Path) -> None:
    store = _store(tmp_path, "web")
    _login_thread(store)
    _save(store, LOGIN.replace("1a2b", "9a2b"), Message(role="user", content="Fix login redirect"))
    _save(_store(tmp_path, "zeron"), DOCS, Message(role="user", content="Other product"))

    for reference in ("#fix-login-redirect-1a2b3c4d", "fix-login-redirect-1a2b3c4d", "1a2b3c4d", LOGIN):
        assert asyncio.run(find_thread(store, reference)).session_id == LOGIN
    for reference in ("#123", "#other-product-5e6f7a8b", "#fix-login-redirect", "#"):
        with pytest.raises(ValueError, match="no thread matches"):
            asyncio.run(find_thread(store, reference))


def test_find_thread_asks_for_a_full_id_when_a_prefix_is_shared(tmp_path: Path) -> None:
    store = _store(tmp_path)
    twin = LOGIN[:-1] + "9"
    for session_id in (LOGIN, twin):
        _save(store, session_id, Message(role="user", content="Fix login redirect"))
    with pytest.raises(ValueError, match="several threads"):
        asyncio.run(find_thread(store, "#fix-login-redirect-1a2b3c4d"))
    assert asyncio.run(find_thread(store, twin)).session_id == twin


def test_session_summaries_carry_the_handle(tmp_path: Path) -> None:
    store = _store(tmp_path, "web")
    _login_thread(store)
    assert asyncio.run(session_summaries(store))[0]["handle"] == "fix-login-redirect-1a2b3c4d"


def test_read_thread_returns_the_conversation_without_the_system_prompt(tmp_path: Path) -> None:
    store = _store(tmp_path / "sessions")
    _login_thread(store)
    store.remember_workspace(LOGIN, tmp_path)
    page = asyncio.run(ReadThreadTool(tmp_path, store=store).run("#fix-login-redirect-1a2b3c4d"))

    assert "Title: Fix login redirect" in page
    assert f"Workspace: {tmp_path.resolve()}" in page
    assert "Messages 1-4 of 4" in page
    assert page.index("[1] user") < page.index("[4] assistant\nThe cookie expired")
    assert 'called read_file {"path": "auth.py"}' in page
    assert "[4,600 more characters]" in page
    assert "secret system prompt" not in page
    assert "Earlier messages" not in page


def test_read_thread_pages_back_through_every_message(tmp_path: Path) -> None:
    store = _store(tmp_path / "sessions")
    _save(store, LOGIN, *(Message(role="user", content=f"m{index} " + "y" * 3_000) for index in range(1, 31)))
    tool = ReadThreadTool(tmp_path, store=store)

    seen: list[int] = []
    before: int | None = None
    while True:
        page = asyncio.run(tool.run(LOGIN, before))
        assert len(page) < PAGE_CHARS + 1_000
        numbers = [int(line[1:line.index("]")]) for line in page.splitlines() if line.endswith("] user")]
        seen = numbers + seen
        if "Earlier messages" not in page:
            break
        before = numbers[0]
    assert seen == list(range(1, 31))


def test_read_thread_reports_an_unknown_thread(tmp_path: Path) -> None:
    tool = ReadThreadTool(tmp_path, store=_store(tmp_path / "sessions"))
    assert asyncio.run(tool.run("#nope-12345678")) == "error: no thread matches #nope-12345678"


def test_read_thread_needs_a_session_store(tmp_path: Path) -> None:
    store = _store(tmp_path / "sessions")
    assert "read_thread" not in [tool.name for tool in build_tools(tmp_path)]
    assert "read_thread" in [tool.name for tool in build_tools(tmp_path, thread_store=store)]


def test_read_thread_card() -> None:
    assert tool_label("read_thread") == ("Read Thread", "#")
    assert tool_detail("read_thread", {"thread": "#fix-1a2b3c4d"}) == "#fix-1a2b3c4d"


def test_thread_mentions_complete_in_place() -> None:
    assert active_thread_mention("Use #log") == (4, "log")
    assert active_thread_mention("Use #log now") is None
    assert active_thread_mention("color:#fff") is None
    assert active_thread_mention("## Heading") is None
    assert complete_thread_mention("Use #log", "fix-1a2b3c4d") == ("Use #fix-1a2b3c4d ", 18)


def _app(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, registry: ScriptedRegistry) -> CodingAgentApp:
    store = _store(tmp_path / "sessions", "tui")
    _login_thread(store)
    _save(store, DOCS, Message(role="user", content="Write the docs"))

    def build(**kwargs):
        return CodingAgent(
            registry=registry,
            model_id="openai:gpt-5.6-luna",
            workspace=tmp_path,
            sink=kwargs["sink"],
            config=kwargs["config"],
            persistence=store,
            session_id=DOCS,
        )

    monkeypatch.setattr("coding_agent.agent.build_agent", build)
    return CodingAgentApp(workspace=tmp_path, enable_learning=False)


class _Registry(ScriptedRegistry):
    def namespaces(self):
        return ("openai",)

    def models(self, provider=None):
        return []


async def _settle(app: CodingAgentApp, pilot) -> None:
    await pilot.pause()
    await app.workers.wait_for_complete(
        [worker for worker in app.workers if worker.group == "thread-options"]
    )
    await pilot.pause()


def test_hash_menu_filters_threads_and_closes(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    app = _app(monkeypatch, tmp_path, _Registry({}))

    async def _run() -> None:
        async with app.run_test() as pilot:
            await pilot.pause()
            menu = app.query_one("#slash-menu", SlashMenu)
            prompt = app.query_one("#prompt")
            await pilot.press("#")
            await _settle(app, pilot)
            assert menu.display and menu.is_thread_selector
            assert [option.session_id for option in menu._threads] == [LOGIN]

            prompt.value = "See #zzz"
            await _settle(app, pilot)
            assert not menu.display

            prompt.value = "See "
            prompt.cursor_position = 4
            await pilot.press("#")
            await _settle(app, pilot)
            assert menu.display
            await pilot.press("backspace")
            await pilot.pause()
            assert prompt.value == "See "
            assert not menu.display

    asyncio.run(_run())


def test_hash_typed_before_the_agent_starts_opens_the_menu(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    app = _app(monkeypatch, tmp_path, _Registry({}))
    start_agent = app._start_agent
    monkeypatch.setattr(app, "_start_agent", lambda: None)

    async def _run() -> None:
        async with app.run_test() as pilot:
            await pilot.pause()
            app.query_one("#prompt").focus()
            await pilot.press("#", "l", "o", "g")
            await _settle(app, pilot)
            menu = app.query_one("#slash-menu", SlashMenu)
            assert app._agent is None and not menu.display

            start_agent()
            await _settle(app, pilot)
            assert menu.display and menu.selected_value == "#fix-login-redirect-1a2b3c4d"

    asyncio.run(_run())


def test_linked_thread_reaches_the_running_agent(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    request = "Continue from #fix-login-redirect-1a2b3c4d please"
    registry = _Registry({"Write the docs": [[("read_thread", {"thread": "#fix-login-redirect-1a2b3c4d"})]]})
    app = _app(monkeypatch, tmp_path, registry)

    async def _run() -> None:
        async with app.run_test() as pilot:
            await pilot.pause()
            prompt = app.query_one("#prompt")
            prompt.value = "Continue from #login"
            await _settle(app, pilot)
            await pilot.press("enter")
            await pilot.pause()
            assert prompt.value == "Continue from #fix-login-redirect-1a2b3c4d "
            assert registry.calls == []

            prompt.value += "please"
            await pilot.press("enter")
            async with asyncio.timeout(20):
                while len(registry.calls) < 2 or app._busy:
                    await pilot.pause(0.02)

    asyncio.run(_run())
    assert registry.calls[0][-1].content == request
    result = registry.calls[1][-1]
    assert result.role == "tool"
    assert "The cookie expired before the redirect." in str(result.content)


def test_list_threads_skips_empty_sessions(tmp_path: Path) -> None:
    store = _store(tmp_path)
    store.remember_workspace(DOCS, tmp_path)
    _login_thread(store)
    assert [thread.session_id for thread in asyncio.run(list_threads(store))] == [LOGIN]
