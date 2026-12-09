"""The Textual interface's modal screens, laid out for the native terminal client.

Each screen is a *page*: absolute drawing operations (fills, borders, styled
rows) for one terminal size, at most one scrolling region, and the keys and
clicks it answers. The client draws pages itself and scrolls locally; a key a
page lists comes back here as an action, with the page's state, and answers
with the next page or with what closing it does.

Geometry follows the Textual screens' CSS (``tui/theme.toml`` and each
screen's own); the content is built by the same code the Textual screens use.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable

from rich.console import RenderableType
from rich.text import Text

from coding_agent.tui.theme import SYMPHONY_COLORS

Row = list[dict[str, Any]]


def color(name: str) -> str:
    return SYMPHONY_COLORS[name].lower()


def percent(total: int, share: float, maximum: int | None = None) -> int:
    """A CSS percentage of ``total`` cells, as Textual rounds it (down), capped at ``maximum``."""
    value = int(total * share / 100)
    return min(value, maximum) if maximum is not None else value


@dataclass
class Scroll:
    x: int
    y: int
    columns: int
    rows: int
    lines: list[Row]
    bg: str
    back: str
    thumb: str
    offset: int = 0
    reset: bool = False

    def payload(self) -> dict[str, Any]:
        lines = [with_bg(line, self.bg) for line in self.lines]
        return {"x": self.x, "y": self.y, "columns": self.columns, "rows": self.rows, "lines": lines,
                "bg": self.bg, "bar": {"back": self.back, "thumb": self.thumb}, "offset": self.offset,
                "reset": self.reset}


@dataclass
class Page:
    columns: int
    rows: int
    backdrop: dict[str, Any] = field(default_factory=dict)
    ops: list[dict[str, Any]] = field(default_factory=list)
    scroll: Scroll | None = None
    keys: dict[str, str] = field(default_factory=dict)
    hits: list[dict[str, Any]] = field(default_factory=list)
    # Seconds after which the client asks for the page again, for screens that show live numbers.
    refresh: float = 0.0
    # A one-line text field the client edits itself: where its text goes and how it looks.
    input: dict[str, Any] | None = None

    def fill(self, x: int, y: int, columns: int, rows: int, bg: str) -> None:
        self.ops.append({"op": "fill", "x": x, "y": y, "columns": columns, "rows": rows, "bg": bg})

    def border(self, x: int, y: int, columns: int, rows: int, fg: str, bg: str, kind: str = "round",
               title: Row | None = None) -> None:
        self.ops.append({"op": "border", "x": x, "y": y, "columns": columns, "rows": rows, "fg": fg, "bg": bg,
                         "kind": kind, "title": with_bg(title or [], bg)})

    def text(self, x: int, y: int, row: Row | str, bg: str, fg: str | None = None, bold: bool = False,
             width: int | None = None) -> None:
        if isinstance(row, str):
            style: dict[str, Any] = {"fg": fg or color("foreground")}
            if bold:
                style["bold"] = True
            row = [{"t": row, "s": style}]
        self.ops.append({"op": "text", "x": x, "y": y, "row": with_bg(row, bg), "width": width})

    def rule(self, x: int, y: int, columns: int, fg: str, bg: str, char: str = "─") -> None:
        self.text(x, y, char * columns, bg, fg)

    def hit(self, x: int, y: int, columns: int, action: str, rows: int = 1) -> None:
        self.hits.append({"x": x, "y": y, "columns": columns, "rows": rows, "action": action})

    def payload(self) -> dict[str, Any]:
        return {"backdrop": self.backdrop, "ops": self.ops, "scroll": self.scroll.payload() if self.scroll else None,
                "keys": self.keys, "hits": self.hits, "refresh": self.refresh, "input": self.input}


DIM_FACTOR = 0.66  # textual.constants.DIM_FACTOR


def dimmed(fg: str, bg: str) -> str:
    """Textual's dim: the text color blended toward its background (``textual.filter.dim_color``)."""
    a, b = int(bg[1:], 16), int(fg[1:], 16)
    channels = []
    for shift in (16, 8, 0):
        low, high = (a >> shift) & 0xFF, (b >> shift) & 0xFF
        channels.append(int(low + (high - low) * DIM_FACTOR))
    return "#" + "".join(f"{value:02x}" for value in channels)


def with_bg(row: Row, bg: str) -> Row:
    """``row`` with ``bg`` behind every segment that has no background of its own.

    Dim text becomes the blended color Textual draws instead of the terminal's dim attribute.
    """
    out: Row = []
    for part in row:
        style = {**part["s"], "bg": part["s"].get("bg", bg)}
        if style.pop("dim", False):
            style["fg"] = dimmed(style.get("fg", color("foreground")), style["bg"])
        out.append({"t": part["t"], "s": style})
    return out


def pad(row: Row, width: int, bg: str, left: int = 0) -> Row:
    """``row`` with ``left`` blank cells before it and blanks after it up to ``width``."""
    from rich.cells import cell_len

    used = left + sum(cell_len(part["t"]) for part in row)
    out: Row = [{"t": " " * left, "s": {"bg": bg}}] if left else []
    out.extend(with_bg(row, bg))
    if used < width:
        out.append({"t": " " * (width - used), "s": {"bg": bg}})
    return out


def blank(width: int, bg: str) -> Row:
    return [{"t": " " * width, "s": {"bg": bg}}]


def body_rows(renderable: RenderableType, width: int, bg: str, left: int = 0, right: int = 0) -> list[Row]:
    """``renderable`` at ``width`` cells less ``left`` and ``right`` padding, padded back to ``width``."""
    from coding_agent.web.terminal import rows_of

    inner = max(1, width - left - right)
    return [pad(row, width, bg, left) for row in rows_of(renderable, inner)]


def scroll_lines(build: Callable[[int], list[Row]], columns: int, rows: int) -> tuple[list[Row], int]:
    """The lines ``build`` lays out at ``columns``, or a cell narrower when they need a scrollbar."""
    lines = build(columns)
    if len(lines) <= rows:
        return lines, columns
    return build(columns - 1), columns - 1


def close_label(page: Page, x: int, y: int, text: str, bg: str, focused: bool = True, fg: str | None = None) -> None:
    """The modal's close control: the type color in bold while it has the focus, as Textual starts it."""
    page.text(x, y, text, bg, color("type") if focused else fg or color("muted"), bold=focused)
    page.hit(x, y, len(text), "close")


# --- /context --------------------------------------------------------------------------


async def context_page(agent: Any, columns: int, rows: int) -> Page:
    import json

    from core_harness import estimate_text_tokens

    from coding_agent.tui.modals import ContextModal

    report = await agent.context_report()
    catalog = agent.skills.catalog
    skills_enabled = agent.config.skills.enabled
    skills = tuple(entry.skill.name for entry in catalog.entries if entry.line) if skills_enabled else ()
    plugins = tuple(plugin.name for plugin in agent.plugins.plugins if plugin.enabled)
    schemas = agent.harness.tool_schemas()
    tool_tokens = estimate_text_tokens(json.dumps(schemas, ensure_ascii=False)) if schemas else 0
    modal = ContextModal(report, skills=skills, skill_tokens=catalog.tokens if skills_enabled else 0,
                         plugins=plugins, tool_tokens=tool_tokens, tool_count=len(schemas))
    meters = modal._render_meters()

    page = Page(columns, rows, backdrop={"dim": 0.52})
    bg, edge = color("background"), color("edge")
    width = percent(columns, 82, 118)
    height = min(percent(rows, 78), 44)
    x, y = (columns - width) // 2, (rows - height) // 2
    page.fill(x, y, width, height, bg)
    page.border(x, y, width, height, edge, bg)
    left, top = x + 3, y + 2
    inner = width - 6
    page.text(left, top, "Context", bg, color("foreground"), bold=True)
    close_label(page, left + inner - 3, top, "Esc", bg)
    body_top = top + 2
    body_height = y + height - 2 - body_top

    def build(span: int) -> list[Row]:
        lines = [[{"t": "─" * span, "s": {"fg": edge, "bg": bg}}]]
        lines.extend(body_rows(meters, span, bg, left=1, right=1))
        return [*lines, blank(span, bg), blank(span, bg)]

    lines, _ = scroll_lines(build, inner, body_height)
    page.scroll = Scroll(left, body_top, inner, body_height, lines, bg, bg, color("overlay"))
    return page


# --- /session ----------------------------------------------------------------------------


async def session_page(agent: Any, columns: int, rows: int) -> Page:
    from coding_agent.addons.persistence.jsonl import JsonlPersistence
    from coding_agent.addons.persistence.presentation import session_images, session_report
    from coding_agent.tui.images import ImageAttachment, image_summary

    report = await session_report(agent)
    store = agent.persistence
    root = store.session_dir(agent.session_id) if isinstance(store, JsonlPersistence) else None
    parts: list[Text] = [Text(report)]
    for index, path in enumerate(session_images(root) if root else [], 1):
        parts.append(Text(f"Image {index} · {path.name}"))
        try:
            parts.append(Text(image_summary(ImageAttachment.from_path(path, f"[Image {index}]"))))
        except OSError:
            parts.append(Text("Image is unavailable."))
    return content_page(columns, rows, "Session archive", parts, align_center=False)


def content_page(columns: int, rows: int, title: str, parts: list[RenderableType], *, align_center: bool) -> Page:
    """``ContentModal``'s chrome (``CONTENT_MODAL_CSS``): a full-size pane with a title, a body and a footer."""
    bg, edge, fg = color("background"), color("edge"), color("foreground")
    page = Page(columns, rows, backdrop={"dim": 0.52} if align_center else {"fill": bg})
    width = percent(columns, 98, 180)
    height = percent(rows, 94)
    x, y = ((columns - width) // 2, (rows - height) // 2) if align_center else (0, 0)
    page.fill(x, y, width, height, bg)
    page.border(x, y, width, height, edge, bg)
    inner_left, inner_right = x + 2, x + width - 2
    close_label(page, inner_right - 3, y + 1, "Esc", bg)
    # The close control docks right: the rest of the pane lays out beside its seven columns.
    span = inner_right - 7 - inner_left
    page.text(inner_left + 1, y + 1, title, bg, fg, bold=True)
    body_top = y + 3
    footer = y + height - 3
    body_height = footer - body_top

    def build(columns_: int) -> list[Row]:
        lines: list[Row] = []
        for part in parts:
            renderable = part.copy() if isinstance(part, Text) else part
            if isinstance(renderable, Text) and not renderable.style:
                renderable.stylize(fg)
            lines.extend(body_rows(renderable, columns_, bg))
        return lines

    lines, _ = scroll_lines(build, span, body_height)
    page.scroll = Scroll(inner_left, body_top, span, body_height, lines, bg, bg, color("overlay"))
    page.text(inner_left + 1, footer, "↑↓ scroll   ·   Esc close", bg, color("muted_dim"))
    return page


# --- /usage ------------------------------------------------------------------------------


async def usage_page(columns: int, rows: int, refresh: bool) -> Page:
    import asyncio

    from core_ai.providers.catalog import configured_provider_ids
    from core_ai.quota import quota_service

    from coding_agent.tui.modals import UsageScreen

    providers = configured_provider_ids()
    results = await asyncio.gather(*(quota_service.get(provider, refresh=refresh) for provider in providers))
    body = UsageScreen._format(list(results))

    bg, fg = color("background"), color("foreground")
    page = Page(columns, rows, backdrop={"dim": 0.6})
    width = min(percent(columns, 80), 90)
    height = percent(rows, 75)
    x, y = (columns - width) // 2, (rows - height) // 2
    page.fill(x, y, width, height, bg)
    page.border(x, y, width, height, color("panel_edge_focus"), bg)
    left, top = x + 3, y + 2
    inner = width - 6
    # #modal-close docks right in .modal-pane, but this pane's own CSS stacks it above the title.
    # The body scroll takes the focus here, and the pane's CSS leaves the control in the text color.
    close_label(page, left, top, "Esc", bg, focused=False, fg=fg)
    page.text(left, top + 1, "Provider usage", bg, fg, bold=True)
    body_top = top + 3
    hint = y + height - 3
    body_height = hint - body_top

    def build(span: int) -> list[Row]:
        renderable = body.copy()
        renderable.style = fg
        return body_rows(renderable, span, bg)

    lines, _ = scroll_lines(build, inner, body_height)
    page.scroll = Scroll(left, body_top, inner, body_height, lines, bg, bg, color("overlay"))
    page.text(left, hint, "R refresh   ·   Esc close", bg, color("muted"))
    page.keys["r"] = "refresh"
    return page


# --- /installed -------------------------------------------------------------------------


def wrapped(text: str, width: int, fg: str, bold: bool = False) -> list[Row]:
    """``text`` as a Static wraps it at ``width``, in one color."""
    from coding_agent.web.terminal import rows_of

    return rows_of(Text(text, style=f"{'bold ' if bold else ''}{fg}"), max(1, width))


def spread(left: Row, right: Row, width: int) -> Row:
    """``left`` then ``right`` flush with the right edge of ``width`` cells."""
    from rich.cells import cell_len

    used = sum(cell_len(part["t"]) for part in [*left, *right])
    return [*left, {"t": " " * max(0, width - used), "s": {}}, *right]


def seg(text: str, fg: str, bold: bool = False) -> dict[str, Any]:
    style: dict[str, Any] = {"fg": fg}
    if bold:
        style["bold"] = True
    return {"t": text, "s": style}


def extension_card(header: Row, blocks: list[list[Row]], width: int) -> list[Row]:
    """``.extension-card``: a thick left edge, padding 1 2 on the surface, at least six rows, then a margin."""
    surface, edge, bg = color("surface"), color("edge"), color("background")
    inner = width - 5
    rows: list[Row] = [[], header, []]
    for block in blocks:
        rows.extend(block)
    rows.append([])
    while len(rows) < 6:
        rows.append([])
    out = [[{"t": "█", "s": {"fg": edge, "bg": surface}}, {"t": "  ", "s": {"bg": surface}},
            *pad(row, inner, surface), {"t": "  ", "s": {"bg": surface}}] for row in rows]
    return [*out, blank(width, bg)]


def installed_page(agent: Any, columns: int, rows: int) -> Page:
    from coding_agent.addons.skills.args import render_args
    from coding_agent.tui.modals import _STATE_LABEL

    skills, plugins = agent.skills, agent.plugins
    catalog, budget = skills.catalog, agent.config.skills.max_context_tokens
    diagnostics = plugins.diagnostics + skills.diagnostics
    bg, edge, fg = color("background"), color("edge"), color("foreground")
    muted, dim_, type_ = color("muted"), color("muted_dim"), color("type")
    total = len(catalog.entries) + len(plugins.plugins)

    page = Page(columns, rows, backdrop={"dim": 0.68})
    width = percent(columns, 86, 128)
    height = percent(rows, 82)
    x, y = (columns - width) // 2, (rows - height) // 2
    page.fill(x, y, width, height, bg)
    page.border(x, y, width, height, edge, bg)
    left, right = x + 3, x + width - 3
    span = right - left
    # Header: title, counter (padding-right 2), close (right-aligned in at least 11 cells).
    page.text(left + 1, y + 2, "Installed extensions", bg, fg, bold=True)
    close = "Esc  close"
    close_x = right - 1 - 11
    counter = f"{total} total"
    page.text(close_x - 2 - len(counter), y + 2, counter, bg, muted)
    page.fill(close_x, y + 2, 11, 1, color("surface"))
    close_label(page, close_x + 1, y + 2, close, color("surface"))
    page.rule(left, y + 4, span, edge, bg)
    page.text(left + 1, y + 5, "Skills and plugins available from your Symphony configuration", bg, muted)
    body_top, footer = y + 7, y + height - 3
    body_height = footer - 1 - body_top

    def build(content: int) -> list[Row]:
        lines: list[Row] = []

        def section(title: str) -> None:
            lines.append(blank(content, bg))
            lines.append(pad([seg(title, type_, bold=True)], content, bg, left=1))
            lines.append(blank(content, bg))

        inner = content - 5
        if not total and not diagnostics:
            lines.extend(empty_state("No extensions installed",
                                     "Add one with: symphony skills add <source>  or  symphony plugins add <source>",
                                     content))
        if catalog.entries:
            of = f" of {budget}" if budget else ""
            section(f"SKILLS  ·  {len(catalog.entries)}  ·  catalog {catalog.tokens}{of} tokens")
            for entry in catalog.entries:
                skill = entry.skill
                cost = f" · {entry.tokens} tok" if entry.tokens else ""
                on = entry.state in {"full", "name-only"}
                header = spread([seg(skill.name, fg, bold=True)],
                                [seg(skill.origin, dim_), seg("  ", dim_),
                                 seg(f"{_STATE_LABEL[entry.state]}{cost}", type_ if on else color("keyword"), bold=True)],
                                inner)
                blocks = [wrapped(skill.description, inner, color("subtext"))]
                if skill.args:
                    blocks.append([[], *wrapped(f"args  {render_args(skill.args)}", inner, dim_)])
                blocks.append([[], *wrapped(f"SKILL.md  {skill.path}", inner, dim_)])
                lines.extend(extension_card(header, blocks, content))
        if plugins.plugins:
            section(f"PLUGINS  ·  {len(plugins.plugins)}")
            for plugin in plugins.plugins:
                header = spread([seg(f"{plugin.name} {plugin.version}".strip(), fg, bold=True)],
                                [seg(plugin.scope, dim_), seg("  ", dim_),
                                 seg("ENABLED" if plugin.enabled else "DISABLED",
                                     type_ if plugin.enabled else color("keyword"), bold=True)],
                                inner)
                blocks = []
                if plugin.description:
                    blocks.append(wrapped(plugin.description, inner, color("subtext")))
                for note in ([plugin.addon_note] if plugin.addon_note else []) + [
                        f"skipped  {label}: {reason}" for label, reason in plugin.skipped] + [str(plugin.root)]:
                    blocks.append([[], *wrapped(note, inner, dim_)])
                lines.extend(extension_card(header, blocks, content))
        if diagnostics:
            section(f"NOTICES  ·  {len(diagnostics)}")
            for item in diagnostics:
                lines.append(blank(content, bg))
                lines.extend(pad(row, content, bg) for row in wrapped(f"{item.level}  {item.render()}", content, dim_))
        return lines

    lines, _ = scroll_lines(build, span - 2, body_height)
    page.scroll = Scroll(left + 1, body_top, span - 2, body_height, lines, bg, bg, color("overlay"))
    page.text(left + 1, footer + 1, "↑↓ scroll   ·   Esc close", bg, dim_)
    return page


def empty_state(title: str, detail: str, width: int) -> list[Row]:
    """``EmptyState``: a note on the surface, padding 4 5, with a margin of 2 above and below.

    Its CSS asks for centered text, but the Group it shows lays its lines out from the left.
    """
    surface, bg = color("surface"), color("background")
    inner = width - 10
    lines: list[Row] = [blank(width, bg), blank(width, bg)] + [blank(width, surface)] * 4
    for text, style in (("◇", f"bold {color('muted')}"), (title, f"bold {color('foreground')}"),
                        (detail, color("muted_dim"))):
        from coding_agent.web.terminal import rows_of

        for row in rows_of(Text(text, style=style), inner):
            lines.append([{"t": " " * 5, "s": {"bg": surface}}, *pad(row, inner, surface),
                          {"t": " " * 5, "s": {"bg": surface}}])
    return [*lines, *([blank(width, surface)] * 4), blank(width, bg), blank(width, bg)]


# --- /learning ---------------------------------------------------------------------------


def wide_header(page: Page, x: int, y: int, width: int, left: Row, right: Row, close: str) -> None:
    """The header of the full-size panes: padding 1 1 0 1, a rule under it, the close control right-aligned
    in at least 11 cells on the surface, ``right`` just before it (margin 2)."""
    bg, surface = color("background"), color("surface")
    inner_left, inner_right = x + 2, x + width - 2
    row_y = y + 2
    page.text(inner_left + 1, row_y, left, bg)
    close_x = inner_right - 1 - 11
    page.fill(close_x, row_y, 11, 1, surface)
    close_label(page, close_x + 11 - len(close), row_y, close, surface)
    if right:
        from rich.cells import cell_len

        page.text(close_x - 2 - sum(cell_len(part["t"]) for part in right), row_y, right, bg)
    page.rule(inner_left, y + 3, inner_right - inner_left, color("edge"), bg)


def full_pane(page: Page) -> tuple[int, int, int, int]:
    """The 98% by 94% pane the diff, learning and provider screens share, centered, padding 0 1."""
    width, height = percent(page.columns, 98, 180), percent(page.rows, 94)
    x, y = (page.columns - width) // 2, (page.rows - height) // 2
    bg = color("background")
    page.fill(x, y, width, height, bg)
    page.border(x, y, width, height, color("edge"), bg)
    return x, y, width, height


def centered_hint(page: Page, x: int, y: int, width: int, text: str) -> None:
    """A ``.modal-footer`` with its text centered: padding 1 1 0 1 inside the pane's padding."""
    left, span = x + 3, width - 6
    page.text(left + max(0, (span - len(text)) // 2), y, text, color("background"), color("muted_dim"))


def tab_bar(page: Page, x: int, y: int, width: int, labels: list[str], active: int) -> None:
    """Textual's ``Tabs``: labels padded by one cell, and the underline that marks the active one."""
    bg, accent, rest = color("background"), "#0178d4", "#202020"
    cursor = x
    spans: list[tuple[int, int]] = []
    for index, label in enumerate(labels):
        page.text(cursor + 1, y, label, bg, color("foreground") if index == active else "#7b7b7b")
        page.hit(cursor, y, len(label) + 2, f"tab:{index}")
        spans.append((cursor + 1, cursor + 1 + len(label)))
        cursor += len(label) + 2
    start, end = spans[active]
    line: Row = []
    if start > x:
        line.append(seg("━" * (start - x - 1) + "╸", rest))
    line.append(seg("━" * (end - start), accent))
    if end < x + width:
        line.append(seg("╺" + "━" * (x + width - end - 1), rest))
    page.text(x, y + 1, line, bg)


def learning_page(agent: Any, workspace: Any, columns: int, rows: int, state: dict[str, Any]) -> Page:
    from coding_agent.addons.learning.store import LearningStore

    store = agent.learning_store or LearningStore(workspace, session_id=agent.session_id)
    session = agent.session_id or store.session_id
    tab = int(state.get("tab", 0)) % 2
    bg, fg = color("background"), color("foreground")
    page = Page(columns, rows, backdrop={"dim": 0.52})
    x, y, width, height = full_pane(page)
    wide_header(page, x, y, width, [seg("learning", fg, bold=True), seg("  ", fg),
                                    seg(f"session {session[:8]}" if session else "no active session", color("muted"))],
                [], "esc  close")
    left, span = x + 2, width - 4
    tab_bar(page, left, y + 4, span, ["Session", "Global"], tab)
    body_top, hint = y + 6, y + height - 2
    markdown = store.scoped_markdown("session", session_id=session) if tab == 0 else store.scoped_markdown("global")

    def build(content: int) -> list[Row]:
        lines = body_rows(Text(markdown, style=color("subtext")), content, bg, left=2, right=2)
        return [*lines, blank(content, bg)]

    lines, _ = scroll_lines(build, span, hint - 1 - body_top)
    page.scroll = Scroll(left, body_top, span, hint - 1 - body_top, lines, bg, bg, color("overlay"), reset=True)
    centered_hint(page, x, hint, width, "click tabs to switch   ·   ↑↓ scroll   ·   Esc close")
    page.keys.update({"left": f"tab:{(tab - 1) % 2}", "right": f"tab:{(tab + 1) % 2}"})
    return page


# --- /diff -------------------------------------------------------------------------------


def diff_page(workspace: Any, columns: int, rows: int, state: dict[str, Any], action: str) -> Page:
    from coding_agent.tui.panels import _numbered_diff, read_workspace_diff, split_diff
    from coding_agent.tui.tool_views import diff_stats

    diff_text = read_workspace_diff(workspace)
    files = split_diff(diff_text)
    index = int(state.get("file", 0))
    collapsed = set(state.get("collapsed", []))
    if files:
        if action == "next":
            index += 1
        elif action == "previous":
            index -= 1
        index %= len(files)
        if action == "collapse":
            collapsed ^= {files[index][0]}
    state["file"], state["collapsed"] = index, sorted(collapsed)

    bg, fg, surface = color("background"), color("foreground"), color("surface")
    string, keyword, muted = color("string"), color("keyword"), color("muted")
    page = Page(columns, rows, backdrop={"dim": 0.52})
    x, y, width, height = full_pane(page)
    path, additions, deletions, counter = "", 0, 0, "0 files"
    if files:
        path = files[index][0]
        additions, deletions = diff_stats(files[index][1].splitlines())
        counter = f"{index + 1} of {len(files)} files"
    left_part = [seg("diff", fg, bold=True), seg("  " + path, color("subtext")), seg("  ", fg),
                 seg(f"+{additions}", string, bold=True), seg("  ", muted), seg(f"−{deletions}", keyword, bold=True)]
    wide_header(page, x, y, width, left_part, [seg(counter, muted)], "esc  close")
    left, span = x + 2, width - 4
    body_top, hint = y + 4, y + height - 2

    def build(content: int) -> list[Row]:
        if not files:
            is_clean = diff_text.strip() in {"", "No local changes found."}
            return empty_state("Working tree is clean" if is_clean else "Diff unavailable",
                               diff_text.strip() or "There are no uncommitted changes to review.", content)
        name, body = files[index]
        plus, minus = diff_stats(body.splitlines())
        type_ = color("type")
        lines: list[Row] = [[seg("─" * content, type_)]]
        stats = [seg(f"+{plus}", string, bold=True), seg(f"  −{minus}", keyword, bold=True)]
        header = spread([seg(" ▸ " if name in collapsed else " ▾ ", type_), seg(name, fg, bold=True)], stats,
                        content - 2)
        lines.append(pad(header, content, surface, left=1))
        if name not in collapsed:
            from coding_agent.web.terminal import rows_of

            patch = rows_of(_numbered_diff(body), content - 2)
            lines.extend(pad(row, content, bg, left=1) for row in patch)
            lines.append(blank(content, bg))
        return [*lines, blank(content, bg)]

    lines, _ = scroll_lines(build, span, hint - 1 - body_top)
    page.scroll = Scroll(left, body_top, span, hint - 1 - body_top, lines, bg, bg, color("overlay"),
                         reset=action in {"next", "previous", ""})
    centered_hint(page, x, hint, width, "↑↓ scroll    n next file    p previous file    enter collapse    esc close")
    page.keys.update({"n": "next", "p": "previous", "enter": "collapse"})
    return page


# --- the agent dashboard (Ctrl+B, /dashboard) ---------------------------------------------

_SAMPLES: dict[int, Any] = {}


def dashboard_page(agent: Any, columns: int, rows: int, state: dict[str, Any], action: str) -> Page:
    from coding_agent.addons.persistence.active import list_active
    from coding_agent.tui.panels import AgentDashboard

    dashboard = AgentDashboard(agent.harness, getattr(agent, "jobs", None))
    dashboard._samples = _SAMPLES
    options: list[Text] = []
    for record in list_active():
        row, sample = dashboard._row_with_sample(record)
        _SAMPLES[record.pid] = sample
        options.append(row)
    for record in list(agent.harness.child_tasks.values()):
        if record.status not in {"running", "background"} or (record.task is not None and record.task.done()):
            continue
        kind = "job" if record.status == "background" else "subagent"
        label = record.label.removeprefix("bash:") if kind == "job" else record.label
        from coding_agent.tui.panels import _clip

        row = Text(f"{kind:8} running  ", style=color("type"))
        row.append(f"{_clip(label, 70)} · {record.child_id[:8]}")
        if kind == "subagent":
            row.append(f"\n         {record.current_tool or 'thinking'}", style=color("subtext"))
        options.append(row)

    selected = int(state.get("selected", 0))
    if options:
        if action == "up":
            selected -= 1
        elif action == "down":
            selected += 1
        selected = max(0, min(selected, len(options) - 1))
    state["selected"] = selected

    panel = "#141414"  # the surface tinted by the focused list: background-tint $foreground 5%
    page = Page(columns, rows, backdrop={"dim": 0.6})
    width, height = percent(columns, 90), percent(rows, 70)
    x, y = (columns - width) // 2, (rows - height) // 2
    page.fill(x, y, width, height, panel)
    edge = color("panel_edge_focus")
    page.border(x, y, width, height, edge, panel,
                title=[seg("─ Agents & background tasks · CPU  RAM  disk · Esc back ", edge)])
    span = width - 4
    lines: list[Row] = []
    if not options:
        lines.extend(pad(row, span, panel) for row in wrapped("No agents are running.", span, color("muted_dim")))
    for index, option in enumerate(options):
        from coding_agent.web.terminal import rows_of

        highlight = index == selected
        option_bg = "#0178d4" if highlight else panel
        for row in rows_of(option, span):
            if highlight:
                row = [{"t": part["t"], "s": {**part["s"], "bold": True}} for part in row]
            lines.append(pad(row, span, option_bg))
    page.scroll = Scroll(x + 2, y + 1, span, height - 2, lines, panel, panel, color("overlay"))
    page.keys.update({"up": "up", "down": "down"})
    page.refresh = 1.0
    return page


# --- /theme ------------------------------------------------------------------------------


def theme_page(agent: Any, workspace: Any, columns: int, rows: int, state: dict[str, Any], action: str) -> Page:
    from rich.console import Group
    from rich.syntax import Syntax

    from coding_agent.tui.modals import SAMPLE_CODE
    from coding_agent.tui.syntax import SYMPHONY_CODE_THEME

    entries = theme_list(agent, workspace)
    names = [name for name, _detail, _palette in entries]
    current = agent.config.theme
    selected = int(state.get("selected", names.index(current) if current in names else 0))
    if action == "up":
        selected = (selected - 1) % len(entries)
    elif action == "down":
        selected = (selected + 1) % len(entries)
    state["selected"] = selected

    panel, light, fg, muted = color("surface"), color("overlay"), color("foreground"), color("muted")
    page = Page(columns, rows, backdrop={})
    width = columns - 6
    span = width - 4
    title = "Theme  ·  ↑↓ preview  ·  Enter use  ·  Esc cancel"
    note = state.get("note", "")
    title_rows = wrapped(title + (f"\n{note}" if note else ""), span, muted)
    name_width = max(len(name) for name in names)
    option_rows: list[Row] = []
    for index, (name, detail, _palette) in enumerate(entries):
        highlight = index == selected
        option_bg = light if highlight else panel
        text_fg = "#e2e2e2" if highlight else fg
        row = [seg(("● " if name == current else "○ "), text_fg, bold=highlight),
               seg(name.ljust(name_width + 2), text_fg, bold=True),
               {"t": detail, "s": {"fg": text_fg, "dim": True, **({"bold": True} if highlight else {})}}]
        option_rows.append(pad(row, span, option_bg, left=1))
    visible = option_rows[:9]
    colors_ = SYMPHONY_COLORS
    status = Text()
    for label, key in (("accent", "accent"), ("success", "string"), ("warning", "number"), ("error", "keyword"),
                       ("muted", "muted")):
        status.append(f" {label} ", style=f"bold {colors_[key]}")
    diff = Text()
    diff.append("+ added line\n", style=f"{colors_['string']} on {colors_.get('diff_added', colors_['surface'])}")
    diff.append("- removed line", style=f"{colors_['keyword']} on {colors_.get('diff_removed', colors_['overlay'])}")
    sample = body_rows(Group(status, Syntax(SAMPLE_CODE, "python", theme=SYMPHONY_CODE_THEME), diff), span, panel,
                       left=1, right=1)
    height = 4 + len(title_rows) + len(visible) + len(sample)
    x, y = 3, rows - height
    page.fill(x, y, width, height, panel)
    page.border(x, y, width, height, color("edge"), panel)
    cursor = y + 2
    for row in title_rows:
        page.text(x + 2, cursor, pad(row, span, panel), panel)
        cursor += 1
    for index, row in enumerate(visible):
        page.text(x + 2, cursor, row, panel)
        page.hit(x + 2, cursor, span, f"pick:{index}")
        cursor += 1
    for row in sample:
        page.text(x + 2, cursor, row, panel)
        cursor += 1
    page.keys.update({"up": "up", "down": "down", "enter": "use", "escape": "cancel"})
    return page


def theme_list(agent: Any, workspace: Any) -> list[tuple[str, str, Any]]:
    from coding_agent.commands.themes_cli import available_themes
    from coding_agent.config.paths import DEFAULT_THEME
    from coding_agent.tui.theme import palette_for

    entries: list[tuple[str, str, Any]] = [(DEFAULT_THEME, "Symphony", None)]
    for theme in available_themes(workspace, agent.config):
        entries.append((theme.qualified_name, theme.base, palette_for(theme)))
    return entries


def show_palette(palette: Any) -> dict[str, Any]:
    """Make ``palette`` the server's theme (the rows it renders) and the effect that recolors the client."""
    from coding_agent.tui.theme import load_active_theme, publish_theme

    publish_theme(load_active_theme(palette))
    return {"type": "palette", "colors": {name: value.lower() for name, value in SYMPHONY_COLORS.items()}}


async def theme_action(agent: Any, workspace: Any, columns: int, rows: int, state: dict[str, Any],
                       action: str) -> dict[str, Any]:
    """The theme picker previews each highlighted theme as it moves; Enter saves it, Esc puts the old one back."""
    from coding_agent.commands.themes_cli import choose_theme
    from coding_agent.config.paths import user_theme_path
    from coding_agent.tui.commands import OVERRIDE_NOTE
    from coding_agent.tui.theme import selected_palette

    entries = theme_list(agent, workspace)
    if "note" not in state:
        state["note"] = OVERRIDE_NOTE if user_theme_path().is_file() else ""
    if "original" not in state:
        state["original"] = agent.config.theme
    if action == "cancel":
        original = next((palette for name, _d, palette in entries if name == state["original"]), None)
        return {"close": True, "effects": [show_palette(original)]}
    if action.startswith("pick:"):
        state["selected"] = int(action.removeprefix("pick:"))
        action = "use"
    if action == "use":
        name = entries[int(state.get("selected", 0)) % len(entries)][0]
        try:
            config = choose_theme(workspace, name)
            palette = selected_palette(config, workspace)
        except ValueError as exc:
            return {"close": True, "effects": [{"type": "notice", "text": f"{exc}. Run /theme to see the themes.",
                                                "tone": "warning"}]}
        agent.config.theme = config.theme
        effects = [show_palette(palette), {"type": "update", "text": f"Theme set to {config.theme}"}]
        if user_theme_path().is_file():
            effects.append({"type": "notice", "text": OVERRIDE_NOTE, "tone": "info"})
        return {"close": True, "effects": effects}
    before = state.get("selected")
    page = theme_page(agent, workspace, columns, rows, state, action)
    effects = []
    if state["selected"] != before:
        effects.append(show_palette(entries[state["selected"]][2]))
    return {"page": page.payload(), "state": state, "effects": effects}


# --- /login: the provider wizard ------------------------------------------------------------


@dataclass
class Wizard:
    """``ProviderWizard``'s steps without its widgets: pick a provider, choose sign-in or a key, then continue."""

    step: str = "pick"
    pending: str | None = None
    selected: int = 0
    error: str = ""
    highlight_continue: bool = False
    flow: Any = None
    token: Any = None
    failed: str = ""
    waiter: Any = None

    def close_flow(self) -> None:
        flow, self.flow = self.flow, None
        if self.waiter is not None:
            self.waiter.cancel()
            self.waiter = None
        if flow is not None:
            flow.close()


_WIZARDS: dict[str, Wizard] = {}


def _wizard_options(wizard: Wizard) -> list[tuple[str, Text]]:
    from core_ai.providers.catalog import PROVIDERS, configured_provider_ids, get_provider, provider_api_key

    from coding_agent.tui import startup

    def text_of(option: Any) -> Text:
        prompt = option.prompt
        return prompt if isinstance(prompt, Text) else Text(str(prompt))

    if wizard.step == "method" and wizard.pending:
        spec = get_provider(wizard.pending)
        del provider_api_key
        return [(str(option.id), text_of(option)) for option in startup._oauth_methods(spec)]
    configured = configured_provider_ids()
    options = [(f"provider:{spec.id}", text_of(startup._provider_row(spec, spec.id in configured))) for spec in PROVIDERS]
    if configured:
        options.append(("continue", text_of(startup._continue_row(configured))))
    return options


def _wizard_show(wizard: Wizard, step: str, provider: str | None = None) -> None:
    from core_ai.providers.catalog import get_provider

    if step == "method" and provider and not get_provider(provider).supports_oauth:
        step = "key"
    wizard.close_flow()
    wizard.step, wizard.pending, wizard.error = step, provider if step != "pick" else None, ""
    if step == "pick":
        options = _wizard_options(wizard)
        wizard.selected = len(options) - 1 if wizard.highlight_continue and options[-1][0] == "continue" else 0
        wizard.highlight_continue = False
    else:
        wizard.selected = 0
    if step == "oauth" and provider:
        from core_ai.oauth import start_login

        try:
            wizard.flow = start_login(provider)
        except Exception as exc:  # noqa: BLE001 - shown to the user, as the Textual wizard does
            _wizard_show(wizard, "method", provider)
            wizard.error = str(exc)
            return
        import asyncio

        async def wait(flow: Any) -> None:
            from core_ai.oauth import LoginCancelled

            try:
                wizard.token = await asyncio.to_thread(flow.wait)
            except LoginCancelled:
                return
            except Exception as exc:  # noqa: BLE001
                wizard.failed = str(exc)

        wizard.token, wizard.failed = None, ""
        wizard.waiter = asyncio.get_running_loop().create_task(wait(wizard.flow))


def _wizard_oauth_done(wizard: Wizard, token: Any) -> None:
    from core_ai.oauth import save_token
    from core_ai.oauth.types import OAuthToken

    from coding_agent.config.credentials import save_provider_auth

    if wizard.step != "oauth" or wizard.pending is None or not isinstance(token, OAuthToken):
        return
    save_token(wizard.pending, token)
    save_provider_auth(wizard.pending, "oauth")
    wizard.highlight_continue = True
    _wizard_show(wizard, "pick")


def _wizard_finish(wizard: Wizard, session_id: str) -> dict[str, Any]:
    """Closing the wizard reloads the agent for its providers and names them (``reload_after_provider``)."""
    from core_ai.providers.catalog import configured_provider_ids, get_provider

    wizard.close_flow()
    _WIZARDS.pop(session_id, None)
    current = configured_provider_ids()
    if not current:
        return {"close": True, "effects": []}
    labels = ", ".join(get_provider(provider_id).label for provider_id in current)
    return {"close": True, "effects": [{"type": "command", "command": "reload"},
                                       {"type": "update", "text": f"Providers ready · {labels}. Use /model to switch."}]}


async def login_action(agent: Any, columns: int, rows: int, state: dict[str, Any], argument: str,
                       action: str) -> dict[str, Any]:
    from core_ai import find_provider
    from core_ai.providers.catalog import get_provider, provider_api_key

    from coding_agent.config.credentials import save_provider_auth, save_provider_settings

    session_id = agent.session_id
    wizard = _WIZARDS.get(session_id)
    if wizard is None or action == "":
        if wizard is not None and not state:
            wizard.close_flow()
        if wizard is None or not state:
            wizard = _WIZARDS[session_id] = Wizard()
            spec = find_provider(argument) if argument else None
            if argument and spec is None:
                from core_ai.providers.catalog import PROVIDERS

                _WIZARDS.pop(session_id, None)
                return {"close": True, "effects": [{"type": "notice", "tone": "warning", "text": (
                    f"Unknown provider: {argument}. Choose {', '.join(item.id for item in PROVIDERS)}.")}]}
            _wizard_show(wizard, "method" if spec is not None else "pick", spec.id if spec is not None else None)
    value = str(state.pop("value", ""))
    options = _wizard_options(wizard) if wizard.step in {"pick", "method"} else []
    if action in {"close", "back"}:
        if wizard.step == "oauth" or wizard.step == "key":
            pending = wizard.pending
            _wizard_show(wizard, "method" if pending and get_provider(pending).supports_oauth else "pick", pending)
        elif wizard.step == "method":
            _wizard_show(wizard, "pick")
        else:
            return _wizard_finish(wizard, session_id)
    elif action in {"up", "down"} and options:
        wizard.selected = (wizard.selected + (1 if action == "down" else -1)) % len(options)
    elif (action == "choose" or action.startswith("pick:")) and options:
        if action.startswith("pick:"):
            wizard.selected = int(action.removeprefix("pick:"))
        option_id = options[wizard.selected][0]
        if option_id == "continue":
            return _wizard_finish(wizard, session_id)
        if option_id.startswith("provider:"):
            _wizard_show(wizard, "method", option_id.split(":", 1)[1])
        elif option_id == "method:oauth" and wizard.pending:
            _wizard_show(wizard, "oauth", wizard.pending)
        elif option_id == "method:key" and wizard.pending:
            spec = get_provider(wizard.pending)
            if spec.requires_key and provider_api_key(spec):
                save_provider_auth(wizard.pending, "key")
                wizard.highlight_continue = True
                _wizard_show(wizard, "pick")
            else:
                _wizard_show(wizard, "key", wizard.pending)
    elif action == "submit" and wizard.step == "key" and wizard.pending:
        spec = get_provider(wizard.pending)
        try:
            if spec.requires_key:
                save_provider_settings(wizard.pending, api_key=value)
                save_provider_auth(wizard.pending, "key")
            else:
                save_provider_settings(wizard.pending, base_url=value)
        except ValueError as exc:
            wizard.error = str(exc)
        else:
            wizard.highlight_continue = True
            _wizard_show(wizard, "pick")
    elif action == "submit" and wizard.step == "oauth" and wizard.flow is not None:
        try:
            _wizard_oauth_done(wizard, wizard.flow.complete_from_paste(value))
        except Exception as exc:  # noqa: BLE001
            wizard.error = str(exc)
    if wizard.step == "oauth":
        if wizard.token is not None:
            _wizard_oauth_done(wizard, wizard.token)
        elif wizard.failed:
            wizard.error = wizard.failed
    state["step"] = wizard.step
    page = login_page(wizard, columns, rows)
    return {"page": page.payload(), "state": state}


def login_page(wizard: Wizard, columns: int, rows: int) -> Page:
    from core_ai.providers.catalog import get_provider

    bg, fg, muted, surface = color("background"), color("foreground"), color("muted"), color("surface")
    page = Page(columns, rows, backdrop={"dim": 0.52})
    x, y, width, height = full_pane(page)
    inner_left, inner_right = x + 2, x + width - 2
    close_label(page, inner_right - 3, y + 1, "Esc", bg, focused=False)
    left = inner_left
    span = inner_right - 7 - inner_left
    spec = get_provider(wizard.pending) if wizard.pending else None
    flow = wizard.flow
    if wizard.step == "pick":
        title, subtitle = "Add a provider", "Choose where Symphony should send model calls. You can add more than one."
    elif wizard.step == "method" and spec is not None:
        title, subtitle = spec.label, "Sign in with a subscription, or use an API key."
    elif wizard.step == "key" and spec is not None:
        if spec.requires_key:
            title, subtitle = f"{spec.label} API key", f"Paste a key from {spec.docs_url}"
        else:
            title, subtitle = f"{spec.label} endpoint", spec.description
    else:
        prompt = flow.prompt if flow is not None else None
        title = prompt.title if prompt is not None else "Sign in"
        subtitle = (f"Code: {prompt.user_code}" if prompt is not None and prompt.user_code
                    else "Finish in the browser, or paste below.")
    # #onboard-title: padding 1 8 0 1 and a rule under it; #onboard-subtitle: padding 1 1 0 1.
    for index, row in enumerate(wrapped(title, span - 9, fg, bold=True)[:1]):
        page.text(left + 1, y + 2 + index, row, bg)
    page.rule(left, y + 3, span, color("edge"), bg)
    page.text(left + 1, y + 5, wrapped(subtitle, span - 2, muted)[0], bg)
    cursor = y + 6
    if wizard.step == "oauth" and flow is not None:
        detail = "\n".join(part for part in (flow.prompt.instructions, flow.prompt.url) if part)
        cursor += 1
        for row in wrapped(detail, span - 2, muted):
            page.text(left + 1, cursor, row, bg)
            cursor += 1
    hint_top = y + height - 3
    if wizard.step in {"pick", "method"}:
        options = _wizard_options(wizard)
        top = cursor + 1
        list_bottom = hint_top - 3
        lines: list[Row] = []
        from coding_agent.web.terminal import rows_of

        for index, (_option_id, prompt) in enumerate(options):
            highlight = index == wizard.selected
            text = prompt.copy()
            if highlight:
                text.stylize(f"bold {color('type')}", 0, len(text.plain.split("\n", 1)[0]))
                text.stylize("bold")
            else:
                text.stylize(color("subtext"), 0, len(text.plain.split("\n", 1)[0]))
            for row in rows_of(text, span - 4):
                lines.append(pad(row, span, surface if highlight else bg, left=2))
            page.hit(left, top + index * 2, span, f"pick:{index}", rows=2)
        page.scroll = Scroll(left, top, span, list_bottom - top + 1, lines, bg, bg, color("overlay"))
        page.keys.update({"up": "up", "down": "down", "enter": "choose", "escape": "back"})
        error_y = list_bottom + 2
    else:
        device = wizard.step == "oauth" and flow is not None and flow.prompt.kind == "device"
        error_y = cursor + 2
        if not device:
            box_y, box_x, box_w = cursor + 1, left + 1, span - 2
            field = "#212121"
            type_ = color("type")
            page.text(box_x, box_y, [seg("▊", bg), seg("▔" * (box_w - 2), type_)], field)
            page.text(box_x, box_y + 1, [seg("▊", bg)], field)
            page.fill(box_x + 1, box_y + 1, box_w - 2, 1, field)
            page.text(box_x, box_y + 2, [seg("▊", bg), seg("▁" * (box_w - 2), type_)], field)
            for row_y in range(box_y, box_y + 3):
                page.text(box_x, row_y, [seg("▊", bg)], type_)
                page.text(box_x + box_w - 1, row_y, [seg("▎", type_)], bg)
            password = wizard.step == "key" and spec is not None and spec.requires_key
            if wizard.step == "key" and spec is not None:
                placeholder = spec.key_placeholder if spec.requires_key else (spec.default_base_url or spec.key_placeholder)
            else:
                placeholder = flow.prompt.paste_hint if flow is not None else ""
            page.input = {"x": box_x + 3, "y": box_y + 1, "columns": box_w - 5, "placeholder": placeholder,
                          "password": password, "fg": fg, "placeholder_fg": "#757575", "bg": field}
            error_y = box_y + 4
        page.keys.update({"enter": "submit", "escape": "back"})
        if wizard.step == "oauth":
            page.refresh = 1.0
    if wizard.error:
        page.text(left + 1, error_y, wrapped(wizard.error, span - 2, color("keyword"))[0], bg)
    # #onboard-hint: two rows under a rule, its padding pushes the text below the pane's edge.
    page.rule(left, error_y + 1 if wizard.step not in {"pick", "method"} else hint_top, span, color("edge"), bg)
    return page


# --- symphony --resume: the resume picker ---------------------------------------------------


async def resume_action(persistence: Any, columns: int, rows: int, state: dict[str, Any],
                        action: str) -> dict[str, Any]:
    """``ResumeApp`` as a page over the server's saved sessions: Enter resumes one, Esc quits."""
    from coding_agent.tui.startup import _row, load_session_options
    from coding_agent.web.terminal import rows_of

    sessions = await load_session_options(persistence)
    if action == "close":
        return {"close": True, "effects": [{"type": "quit"}]}
    selected = max(0, min(int(state.get("selected", 0)), len(sessions) - 1))
    if action in {"up", "down"} and sessions:
        selected = (selected + (1 if action == "down" else -1)) % len(sessions)
    if action.startswith("pick:"):
        selected = int(action.removeprefix("pick:"))
        action = "choose"
    if action == "choose" and sessions:
        chosen = sessions[selected].session_id
        return {"close": True, "effects": [{"type": "resume", "session_id": chosen,
                                            "workspace": persistence.session_workspace(chosen)}]}
    state["selected"] = selected

    bg, fg, muted, surface, type_ = (color("background"), color("foreground"), color("muted"), color("surface"),
                                     color("type"))
    page = Page(columns, rows, backdrop={"fill": bg})
    left, span = 2, columns - 4
    page.text(left, 1, "Resume a previous session", bg, fg, bold=True)
    page.text(left, 3, "Select a conversation to continue", bg, muted)
    top, bottom = 5, rows - 2
    # The focused list: padding 0 1 in its focus tint, options inside it with padding 0 2.
    tint = "#141414"
    page.fill(left, top, span, bottom - top + 1, tint)
    lines: list[Row] = []
    width = max(1, columns - 7)
    for index, session in enumerate(sessions):
        highlight = index == selected
        option = _row(session, width).prompt
        for row in rows_of(option, span - 6):
            if highlight:
                row = [{"t": part["t"], "s": {**part["s"], "fg": part["s"].get("fg", type_), "bold": True}}
                       for part in row]
            else:
                row = [{"t": part["t"], "s": {**part["s"], "fg": part["s"].get("fg", "#e0e0e0")}} for part in row]
            lines.append(pad(row, span - 2, surface if highlight else bg, left=2))
        page.hit(left + 1, top + index * 2, span - 2, f"pick:{index}", rows=2)
    page.scroll = Scroll(left + 1, top, span - 2, bottom - top + 1, lines, bg, bg, color("overlay"))
    hint = "↑↓ select   Enter resume   Esc quit"
    page.text(left + span - len(hint), rows - 1, hint, bg, color("muted_dim"))
    page.keys.update({"up": "up", "down": "down", "enter": "choose"})
    return {"page": page.payload(), "state": state}


# --- dispatch ----------------------------------------------------------------------------


async def screen(agent: Any, workspace: Any, name: str, argument: str, columns: int, rows: int,
                 state: dict[str, Any], action: str) -> dict[str, Any]:
    """The page ``name`` shows at ``columns`` by ``rows`` after ``action``, or what closing it does.

    Answers ``{"page", "state"}`` while the screen stays open, and ``{"close": True, "effects"}``
    once it closes; ``effects`` are the command effects the closing applies.
    """
    if name == "theme":
        return await theme_action(agent, workspace, columns, rows, state, action)
    if name == "login":
        return await login_action(agent, columns, rows, state, argument, action)
    if action == "close":
        return {"close": True, "effects": []}
    if action.startswith("tab:"):
        state["tab"] = int(action.removeprefix("tab:"))
    if name == "context":
        page = await context_page(agent, columns, rows)
    elif name == "session":
        page = await session_page(agent, columns, rows)
    elif name in {"installed", "extensions"}:
        page = installed_page(agent, columns, rows)
    elif name == "learning":
        page = learning_page(agent, workspace, columns, rows, state)
    elif name == "diff":
        page = diff_page(workspace, columns, rows, state, action)
    elif name == "dashboard":
        page = dashboard_page(agent, columns, rows, state, action)
    elif name == "usage":
        page = await usage_page(columns, rows, refresh=action == "refresh")
    else:
        return {"close": True, "effects": [{"type": "notice", "text": f"/{name} is not drawn by the native client yet.",
                                            "tone": "warning"}]}
    return {"page": page.payload(), "state": state}
