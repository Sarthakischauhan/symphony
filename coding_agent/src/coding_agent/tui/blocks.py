from __future__ import annotations

import re
from typing import Hashable

from rich.console import Group, RenderableType
from rich.segment import Segment
from rich.style import Style
from rich.text import Text
from textual import events
from textual.containers import Vertical
from textual.geometry import Size
from textual.selection import Selection
from textual.strip import Strip
from textual.widgets import Static

from coding_agent.system.open_url import open_url
from coding_agent.tui.theme import SYMPHONY_COLORS

FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})")

LINK = re.compile(r"\[([^\]]+)\]\((https?://[^)\s]+)\)|(https?://[^\s)]+)")

NO_SIZE = Size(0, 0)

BLOCK_CHARS = 1000


def settled_end(text: str, start: int = 0) -> int:
    end = position = start
    fence = ""
    for line in text[start:].splitlines(keepends=True):
        position += len(line)
        if marker := FENCE.match(line):
            if not fence:
                fence = marker.group(1)[0]
            elif marker.group(1)[0] == fence:
                fence = ""
        elif not fence and not line.strip() and line.endswith("\n"):
            end = position
    return end


def close_dangling_markers(source: str) -> str:
    if sum(1 for line in source.splitlines() if FENCE.match(line)) % 2:
        return source
    length = len(source)
    index = source.rfind("\n\n") + 1
    opened: list[tuple[str, int]] = []
    code_marker = ""
    code_at = -1
    while index < length:
        character = source[index]
        if character == "\\":
            index += 2
            continue
        if character in "`*":
            run = len(source[index:]) - len(source[index:].lstrip(character))
            if character == "`":
                if code_at < 0:
                    code_marker, code_at = source[index : index + run], index
                elif run == len(code_marker):
                    code_marker, code_at = "", -1
            elif code_at < 0:
                before = source[index - 1] if index else " "
                after = source[index + run] if index + run < length else character
                for marker in ("**",) * (run // 2) + ("*",) * (run % 2):
                    if opened and opened[-1][0] == marker and not before.isspace():
                        opened.pop()
                    elif not after.isspace():
                        opened.append((marker, index))
            index += run
            continue
        index += 1
    if code_at >= 0:
        opened.append((code_marker, code_at))
    closed = source
    for marker, position in reversed(opened):
        if closed[position + len(marker) :].strip():
            closed = closed.rstrip() + marker
        else:
            closed = closed[:position].rstrip()
    return closed


def link_at(content: str, event: events.Click) -> str | None:
    lines = (content or "").splitlines()
    if not 0 <= event.y < len(lines):
        found = [match.group(2) or match.group(3) for match in LINK.finditer(content or "")]
        return found[0] if len(found) == 1 else None
    for match in LINK.finditer(lines[event.y]):
        if match.start() <= event.x <= match.end():
            return match.group(2) or match.group(3)
    return None


class SelectableStatic(Static):

    ALLOW_SELECT = True

    def update_fitted(self, content: object) -> None:
        width, before = self._content_height_cache
        self.update(content, layout=False)
        if not self.is_mounted or width is None or self.get_content_height(NO_SIZE, NO_SIZE, width) != before:
            self.refresh(layout=True)

    def get_selection(self, selection: Selection) -> tuple[str, str] | None:
        if self._dirty_regions:
            self._render_content()
        lines = [line.text.rstrip() for line in self._render_cache.lines]
        if not lines:
            return "", "\n"
        start, end = selection
        if start is not None and end is not None and min(start.y, end.y) >= len(lines):
            return "", "\n"
        return selection.extract("\n".join(lines)), "\n"

    def render_line(self, y: int) -> Strip:
        line = super().render_line(y)
        selection = self.text_selection
        if selection is None or (span := selection.get_span(y)) is None:
            return line.apply_offsets(0, y)
        start, end = span
        if end == -1:
            end = len(line.text)
        highlight = Style(bgcolor=SYMPHONY_COLORS["overlay"])
        segments: list[Segment] = []
        offset = 0
        for text, style, control in line:
            left = max(0, min(len(text), start - offset))
            right = max(left, min(len(text), end - offset))
            if left:
                segments.append(Segment(text[:left], style, control))
            if right > left:
                segments.append(Segment(text[left:right], (style or Style()) + highlight, control))
            if right < len(text):
                segments.append(Segment(text[right:], style, control))
            offset += len(text)
        return Strip(segments, line.cell_length).apply_offsets(0, y)


class Block(SelectableStatic):

    def __init__(self, stream: BlockStream, source: str = "", *, final: bool = True, first: bool = True) -> None:
        super().__init__(classes="block")
        self.stream = stream
        self.source = source
        self.final = final
        self.first = first
        self._cache: tuple[Hashable, RenderableType] | None = None
        self.display = bool(source)

    def show(self, source: str, *, final: bool, first: bool) -> None:
        if (source, final, first) == (self.source, self.final, self.first):
            return
        self.source, self.final, self.first = source, final, first
        self.display = bool(source)
        if self.is_mounted and self.display:
            width, before = self._content_height_cache
            self.refresh()
            if width is None or self.get_content_height(NO_SIZE, NO_SIZE, width) != before:
                self.refresh(layout=True)

    def render(self) -> RenderableType:
        key = (self.source, self.final, self.first, self.stream.style_key())
        if self._cache is None or self._cache[0] != key:
            body = self.stream.render_block(self.source, final=self.final)
            self._cache = (key, body if self.first else Group(Text(), body))
        return self._cache[1]

    def on_click(self, event: events.Click) -> None:
        if href := link_at(self.source, event):
            open_url(href)
            event.stop()


class BlockStream(Vertical):

    DEFAULT_CSS = """
    BlockStream { height: auto; }
    BlockStream > .block { height: auto; }
    """

    def __init__(self, text: str = "", *, final: bool = True, classes: str = "") -> None:
        super().__init__(classes=classes)
        self.text = text
        self.final = final
        self._settled = 0
        self._blocks: list[Block] = []
        self._tail: Block | None = None

    def render_block(self, source: str, *, final: bool) -> RenderableType:
        return Text(source)

    def style_key(self) -> Hashable:
        return None

    def compose(self):  # type: ignore[no-untyped-def]
        self._tail = Block(self)
        self._sync()
        yield from self._blocks
        yield self._tail

    def set_text(self, text: str, *, final: bool) -> None:
        if (text, final) == (self.text, self.final):
            return
        if not text.startswith(self.text[: self._settled]):
            for block in self._blocks:
                block.remove()
            self._blocks, self._settled = [], 0
        self.text, self.final = text, final
        if self._tail is not None:
            self._sync()

    def _sync(self) -> None:
        assert self._tail is not None
        text, final = self.text, self.final
        end = self._settled if final else settled_end(text, self._settled)
        if end > self._settled:
            settled = text[self._settled : end]
            last = self._blocks[-1] if self._blocks else None
            if last is not None and len(last.source) < BLOCK_CHARS:
                last.show(last.source + settled, final=True, first=last.first)
            else:
                block = Block(self, settled, first=last is None)
                self._blocks.append(block)
                if self.is_mounted:
                    self.mount(block, before=self._tail)
            self._settled = end
        self._tail.show(text[end:] or ("" if self._blocks else " "), final=final, first=not self._blocks)
