"""The TUI as a client of Symphony Web: URL parsing, SSE frames, the remote session, and the app attached to a server."""

import asyncio
import os
import time

import pytest

from coding_agent.tui.remote import (
    RemoteSession,
    ServerAddress,
    content_text,
    parse_server_url,
    sse_frames,
)


def test_server_url_takes_the_token_from_its_fragment_or_the_environment():
    assert parse_server_url("http://127.0.0.1:4096/#abc", env={}) == ServerAddress("http://127.0.0.1:4096", "abc")
    assert parse_server_url("http://127.0.0.1:4096", env={"SYMPHONY_SERVER_TOKEN": "env"}).token == "env"
    with pytest.raises(ValueError, match="token"):
        parse_server_url("http://127.0.0.1:4096", env={})
    # The guard checks the exact Host, and the token is sent unencrypted: loopback only.
    for url in ("http://localhost:4096/#t", "https://127.0.0.1:4096/#t", "http://10.0.0.2:4096/#t", "http://127.0.0.1/#t"):
        with pytest.raises(ValueError, match="127.0.0.1"):
            parse_server_url(url, env={})


def test_content_text_sends_text_and_refuses_images():
    assert content_text("hi") == "hi"
    assert content_text([{"type": "text", "text": "a"}, {"type": "text", "text": "b"}]) == "ab"
    with pytest.raises(ValueError, match="Images"):
        content_text([{"type": "text", "text": "a"}, {"type": "image", "data": "x"}])


def test_sse_frames_parse_ids_events_and_multiline_data():
    async def lines():
        for line in [": keepalive", "id: s:h:1", "event: text_delta", 'data: {"a":', "data: 1}", "", "", "data: tail"]:
            yield line

    async def collect():
        return [frame async for frame in sse_frames(lines())]

    assert asyncio.run(collect()) == [("s:h:1", "text_delta", '{"a":\n1}'), ("", "message", "tail")]


def _address(web) -> ServerAddress:
    return ServerAddress(web.origin, web.token)


@pytest.mark.slow
def test_remote_session_runs_a_prompt_and_answers_its_approval(web):
    (web.workspace / "web-result.txt").write_text("Original content\n")

    async def scenario():
        remote = RemoteSession(_address(web))
        seen: list[tuple[str, dict]] = []
        answered: list[bool] = []

        def handle(name, payload):
            seen.append((name, payload))
            if name == "question_asked" and payload.get("kind") == "approval":
                answer = remote.answer(payload["request_id"], payload["choices"][0])
                answered.append(True)
                asyncio.get_running_loop().create_task(answer)

        await remote.open()
        follower = asyncio.create_task(remote.follow(handle))
        try:
            plain = await asyncio.wait_for(remote.run("hello"), 30)
            written = await asyncio.wait_for(remote.run("write a file"), 30)
        finally:
            follower.cancel()
            await remote.close()
        return plain, written, seen, answered

    plain, written, seen, answered = asyncio.run(scenario())
    assert plain["status"] == "completed" and written["status"] == "completed"
    kinds = [name for name, _ in seen]
    assert "run_completed" in kinds and "done" not in kinds
    assert any(p.get("delta") == "Web task completed" for n, p in seen if n == "text_delta")
    if answered:
        assert "question_asked" in kinds
    assert (web.workspace / "web-result.txt").read_text() == "Web works\n"


@pytest.mark.slow
def test_remote_interrupt_stops_the_run_on_the_server(web):
    async def scenario():
        remote = RemoteSession(_address(web))
        started = asyncio.Event()

        def handle(name, payload):
            # Once the turn is under way; an interrupt that lands before the harness
            # starts its turn ends the run as failed (HarnessCancelled) on the server.
            if name == "turn_started":
                started.set()

        await remote.open()
        follower = asyncio.create_task(remote.follow(handle))
        try:
            run = asyncio.create_task(remote.run("slow task"))
            await asyncio.wait_for(started.wait(), 30)
            assert await remote.interrupt()
            done = await asyncio.wait_for(run, 30)
            assert not await remote.interrupt()  # nothing running now
            return done
        finally:
            follower.cancel()
            await remote.close()

    done = asyncio.run(scenario())
    assert done["status"] == "cancelled", done


@pytest.mark.slow
def test_tui_attached_to_a_server_streams_the_server_run(web, tmp_path):
    from coding_agent.tui.app import CodingAgentApp
    from coding_agent.tui.composer import PromptInput
    from coding_agent.tui.transcript import AssistantMessage

    # The window's own folder differs from the server's: the server's workspace is shown.
    app = CodingAgentApp(workspace=tmp_path / "elsewhere", server=_address(web))

    async def scenario():
        async with app.run_test(size=(110, 32)) as pilot:
            deadline = time.monotonic() + 30
            while app._remote is None:
                assert time.monotonic() < deadline, "TUI did not connect"
                await pilot.pause(0.05)
            assert app._agent is None and app.workspace.resolve() == web.workspace.resolve()
            prompt = app.query_one("#prompt", PromptInput)
            prompt.load_text("hello from the tui")
            await pilot.press("enter")
            while not any("Web task completed" in m.message_text for m in app.query(AssistantMessage)) or app._busy:
                assert time.monotonic() < deadline, "the server's reply did not reach the transcript"
                await pilot.pause(0.05)
            await pilot.pause(0.2)
            shot = os.environ.get("SYMPHONY_TUI_SCREENSHOT")
            if shot:
                app.save_screenshot(shot)

    asyncio.run(scenario())
    assert web.backend.sessions, "the TUI's session is held by the server"
