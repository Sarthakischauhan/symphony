
from __future__ import annotations

import asyncio

import pytest
from rich.console import RenderableType
from rich.text import Text
from textual.app import App, ComposeResult
from textual.containers import VerticalScroll

from coding_agent.tui.blocks import BLOCK_CHARS, Block, BlockStream, settled_end


@pytest.mark.parametrize(
    ("text", "end"),
    [
        ("one", 0),
        ("one\n", 0),
        ("one\n\n", 5),
        ("one\n\ntwo", 5),
        ("one\n\ntwo\n\nthr", 10),
        ("one\n  \ntwo", 7),
        ("```py\nx = 1\n\ny = 2", 0),
        ("```py\nx = 1\n\ny = 2\n```\n\nafter", 24),
        ("~~~\n```\n\n~~~\n\nz", 14),
        ("before\n\n```\nopen\n\n", 8),
    ],
)
def test_settled_end_is_the_last_blank_line_outside_a_fence(text: str, end: int) -> None:
    assert settled_end(text) == end


def test_settled_end_resumes_from_an_earlier_result() -> None:
    text = "a\n\nb\n\nc"
    assert settled_end(text, settled_end("a\n\nb")) == settled_end(text) == 6


class Recording(BlockStream):

    def __init__(self) -> None:
        self.rendered: list[str] = []
        super().__init__(final=False)

    def render_block(self, source: str, *, final: bool) -> RenderableType:
        self.rendered.append(source)
        return Text(source)


class StreamApp(App[None]):
    def compose(self) -> ComposeResult:
        with VerticalScroll():
            yield Recording()


PARAGRAPH = "A sentence that the stream keeps adding to the reply as it goes. " * 3 + "\n\n"


def test_no_paint_renders_more_than_a_bounded_block() -> None:

    async def run() -> None:
        app = StreamApp()
        async with app.run_test(size=(80, 24)) as pilot:
            stream = app.query_one(Recording)
            text = PARAGRAPH * 60
            for end in range(0, len(text) + 1, 37):
                stream.set_text(text[:end], final=False)
                await pilot.pause()
            stream.set_text(text, final=True)
            await pilot.pause()
            bound = BLOCK_CHARS + len(PARAGRAPH)
            assert max(len(source) for source in stream.rendered) <= bound
            assert sum(len(source) for source in stream.rendered) < 40 * len(text)
            blocks = list(stream.query(Block))
            assert len(blocks) <= len(text) // BLOCK_CHARS + 2
            assert "".join(block.source for block in blocks) == text

    asyncio.run(run())


def test_an_unchanged_text_does_not_render_again() -> None:
    async def run() -> None:
        app = StreamApp()
        async with app.run_test(size=(80, 24)) as pilot:
            stream = app.query_one(Recording)
            stream.set_text("one\n\ntwo", final=False)
            await pilot.pause()
            before = len(stream.rendered)
            stream.set_text("one\n\ntwo", final=False)
            stream.refresh()
            await pilot.pause()
            assert len(stream.rendered) == before

    asyncio.run(run())


def test_rewritten_text_starts_over() -> None:
    async def run() -> None:
        app = StreamApp()
        async with app.run_test(size=(80, 24)) as pilot:
            stream = app.query_one(Recording)
            stream.set_text("first\n\nsecond", final=False)
            await pilot.pause()
            stream.set_text("other\n\ntext", final=True)
            await pilot.pause()
            assert "".join(block.source for block in stream.query(Block) if block.display) == "other\n\ntext"

    asyncio.run(run())


def test_the_tail_hides_once_the_text_ends_on_a_boundary() -> None:
    async def run() -> None:
        app = StreamApp()
        async with app.run_test(size=(80, 24)) as pilot:
            stream = app.query_one(Recording)
            stream.set_text("done\n\n", final=False)
            await pilot.pause()
            shown = [block for block in stream.query(Block) if block.display]
            assert [block.source for block in shown] == ["done\n\n"]
            assert not stream._tail.display

    asyncio.run(run())
