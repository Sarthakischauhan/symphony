
from __future__ import annotations

from collections.abc import Iterator

from markdown_it import MarkdownIt
from markdown_it.tree import SyntaxTreeNode
from rich.console import Group, RenderableType
from rich.padding import Padding
from rich.style import Style
from rich.table import Table
from rich.text import Text

from coding_agent.tui.blocks import close_dangling_markers

PARSER = MarkdownIt("commonmark").enable("strikethrough")


BULLETS = ("•", "◦", "▪")


QUOTE_BAR = "│"


RULE = "───"


CODE_BLOCK_INDENT = 2


PLAIN = Style()


BOLD = Style(bold=True)


ITALIC = Style(italic=True)


STRIKE = Style(strike=True)


LINK = Style(underline=True)


HEADING = Style(bold=True)


TOP_HEADING = Style(bold=True, underline=True)


BLOCK_SEPARATOR = " · "


def render_thinking(source: str, *, code_style: Style, streaming: bool) -> RenderableType:
    text = close_dangling_markers(source) if streaming else source
    root = SyntaxTreeNode(PARSER.parse(text))
    rendered = render_blocks(root.children, code_style, depth=0, loose=True)
    return Group(*rendered) if rendered else Text(" ")


def render_blocks(
    nodes: list[SyntaxTreeNode], code_style: Style, *, depth: int, loose: bool
) -> list[RenderableType]:
    rendered: list[RenderableType] = []
    for node in nodes:
        if rendered and loose:
            rendered.append(Text())
        rendered.append(render_block(node, code_style, depth=depth))
    return rendered


def render_block(node: SyntaxTreeNode, code_style: Style, *, depth: int) -> RenderableType:
    match node.type:
        case "paragraph":
            return render_inline(node.children, code_style, PLAIN)
        case "heading":
            style = TOP_HEADING if node.tag == "h1" else HEADING
            return render_inline(node.children, code_style, style)
        case "bullet_list" | "ordered_list":
            return render_list(node, code_style, depth=depth)
        case "blockquote":
            grid = Table.grid(expand=True, padding=0)
            grid.add_column(width=2, no_wrap=True)
            grid.add_column(ratio=1)
            body = render_blocks(node.children, code_style, depth=depth, loose=True)
            grid.add_row(Text(QUOTE_BAR), Group(*body))
            return grid
        case "fence" | "code_block":
            code = Text(node.content.rstrip("\n"), style=code_style)
            return Padding(code, (0, 0, 0, CODE_BLOCK_INDENT))
        case "hr":
            return Text(RULE)
        case _:
            return Text(node.content.rstrip("\n"))


def render_list(node: SyntaxTreeNode, code_style: Style, *, depth: int) -> Table:
    if node.type == "ordered_list":
        start = int(node.attrs.get("start", 1))
        markers = [f"{start + offset}." for offset in range(len(node.children))]
    else:
        markers = [BULLETS[depth % len(BULLETS)]] * len(node.children)
    grid = Table.grid(expand=True, padding=0)
    grid.add_column(width=max(len(marker) for marker in markers) + 1, no_wrap=True)
    grid.add_column(ratio=1)
    for marker, item in zip(markers, node.children):
        loose = any(not child.hidden for child in item.children if child.type == "paragraph")
        body = render_blocks(item.children, code_style, depth=depth + 1, loose=loose)
        grid.add_row(Text(marker), Group(*body))
    return grid


def render_inline(nodes: list[SyntaxTreeNode], code_style: Style, style: Style) -> Text:
    text = Text(style=style)
    for node in nodes:
        append_inline(text, node, code_style, PLAIN)
    return text


def append_inline(text: Text, node: SyntaxTreeNode, code_style: Style, style: Style) -> None:
    match node.type:
        case "inline":
            for child in node.children:
                append_inline(text, child, code_style, style)
        case "strong" | "em" | "s" | "link" | "image":
            emphasis = {"strong": BOLD, "em": ITALIC, "s": STRIKE}.get(node.type, LINK)
            href = str((node.attrs or {}).get("href") or "")
            if node.type == "link" and href.startswith(("http://", "https://")):
                emphasis = emphasis + Style(link=href)
            for child in node.children:
                append_inline(text, child, code_style, style + emphasis)
        case "code_inline":
            text.append(node.content, style=style + code_style)
        case "softbreak" | "hardbreak":
            text.append("\n")
        case _:
            text.append(node.content, style=style)


def thinking_plain_text(source: str) -> str:
    blocks = (" ".join(block.split()) for block in plain_blocks(SyntaxTreeNode(PARSER.parse(source))))
    return BLOCK_SEPARATOR.join(block for block in blocks if block)


def plain_blocks(node: SyntaxTreeNode) -> Iterator[str]:
    if node.type == "inline":
        yield "".join(plain_inline(child) for child in node.children)
    elif node.children:
        for child in node.children:
            yield from plain_blocks(child)
    else:
        yield node.content


def plain_inline(node: SyntaxTreeNode) -> str:
    if node.type in {"softbreak", "hardbreak"}:
        return " "
    if node.children:
        return "".join(plain_inline(child) for child in node.children)
    return node.content
