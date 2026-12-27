from __future__ import annotations

import asyncio
import re
import subprocess
from pathlib import Path

from rich.text import Text
from textual import events
from textual.binding import Binding
from textual.containers import Container, Horizontal
from textual.widgets import Static
from textual.worker import get_current_worker

from coding_agent.tui.base import EmptyState, ModalBase, ModalCloseButton, ModalScroll
from coding_agent.tui.responsive import NARROW_WIDTH
from coding_agent.tui.theme import DIFF_MODAL_CSS, SYMPHONY_COLORS
from coding_agent.tui.widgets.patch import diff_stats

CARD_MOUNT_BATCH = 4

GIT_DIFF_TIMEOUT_S = 10.0

_HUNK_RE = re.compile(r"@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@(.*)")


def read_workspace_diff(workspace: Path) -> str:
    try:
        result = subprocess.run(
            ["git", "-C", str(workspace), "diff", "--unified=3", "--", "."],
            check=False,
            capture_output=True,
            text=True,
            timeout=GIT_DIFF_TIMEOUT_S,
        )
    except Exception as exc:  # noqa: BLE001
        return f"Failed to run git diff: {exc}"

    output = (result.stdout or "").strip()
    if output:
        return output
    if result.returncode != 0:
        err = (result.stderr or "").strip()
        return err or "git diff failed"
    return "No local changes found."


def split_diff(diff_text: str) -> list[tuple[str, str]]:
    files: list[tuple[str, str]] = []
    path = ""
    lines: list[str] = []
    for line in diff_text.splitlines():
        if line.startswith("diff --git "):
            if path:
                files.append((path, "\n".join(lines)))
            paths = line.removeprefix("diff --git ")
            path = paths.split(" b/", 1)[-1].removeprefix("b/")
            lines = []
        elif line.startswith(("index ", "--- ", "+++ ", "new file", "deleted file")):
            continue
        elif path:
            lines.append(line)

    if path:
        files.append((path, "\n".join(lines)))
    return files


class DiffFileCard(Container):
    def __init__(self, path: str, body: str, *, patch: Text | None = None) -> None:
        self.path = path
        self.body = body
        self.patch = patch
        self.additions, self.deletions = diff_stats(body.splitlines())
        super().__init__(classes="diff-file-card")

    def compose(self):  # type: ignore[no-untyped-def]
        stats = Text()
        stats.append(f"+{self.additions}", style="bold " + SYMPHONY_COLORS["string"])
        stats.append(f"  −{self.deletions}", style="bold " + SYMPHONY_COLORS["keyword"])
        with Horizontal(classes="diff-file-header"):
            yield Static("▾", classes="diff-file-chevron")
            yield Static(Text(self.path, style="bold " + SYMPHONY_COLORS["foreground"]), classes="diff-file-path")
            yield Static(stats, classes="diff-file-stats")
        patch = self.patch if self.patch is not None else _numbered_diff(self.body)
        yield Static(patch, classes="diff-patch", markup=False)

    def toggle_collapsed(self) -> bool:
        collapsed = self.has_class("collapsed")
        if collapsed:
            self.remove_class("collapsed")
        else:
            self.add_class("collapsed")
        self.query_one(".diff-file-chevron", Static).update("▸" if not collapsed else "▾")
        return not collapsed


class DiffModal(ModalBase[None]):
    CSS = DIFF_MODAL_CSS
    BINDINGS = [
        Binding("escape", "close_modal", "Close", show=False, priority=True),
        Binding("n", "next_file", "Next file", show=False, priority=True),
        Binding("p", "previous_file", "Previous file", show=False, priority=True),
        Binding("enter", "toggle_collapse", "Collapse", show=False, priority=True),
    ]

    def __init__(self, workspace: Path) -> None:
        super().__init__()
        self.workspace = workspace
        self._file_data: list[tuple[str, str]] = []
        self._file_index = 0
        self._cards: list[DiffFileCard] = []

    def compose(self):  # type: ignore[no-untyped-def]
        with Container(id="diff-pane", classes="modal-pane"):
            yield Horizontal(
                Static("diff", id="diff-title"),
                Static("", id="diff-path"),
                Static(
                    Text.assemble(
                        ("+0", "bold " + SYMPHONY_COLORS["string"]),
                        ("  ", SYMPHONY_COLORS["muted"]),
                        ("−0", "bold " + SYMPHONY_COLORS["keyword"]),
                    ),
                    id="diff-total-stats",
                ),
                Static("", id="diff-header-spacer"),
                Static("loading", id="diff-file-counter"),
                ModalCloseButton("esc  close", id="modal-close"),
                id="diff-header",
            )
            with ModalScroll(id="diff-body", classes="modal-body"):
                yield EmptyState("Loading diff", "Running git diff…", id="diff-loading")
            yield Static(
                "n next   p previous   esc close" if self.app.size.width < NARROW_WIDTH else
                "↑↓ scroll    n next file    p previous file    enter collapse    esc close",
                id="diff-hint",
                classes="modal-footer",
            )

    def on_mount(self) -> None:
        self.run_worker(self._read_diff, thread=True, group="workspace-diff", exit_on_error=False)

    def _read_diff(self) -> None:
        diff_text = read_workspace_diff(self.workspace)
        files = split_diff(diff_text)
        patches = [_numbered_diff(file_body) for _path, file_body in files]
        if not get_current_worker().is_cancelled:
            self.app.call_from_thread(self._show_diff, diff_text, files, patches)

    async def _show_diff(
        self, diff_text: str, files: list[tuple[str, str]], patches: list[Text]
    ) -> None:
        if not self.is_attached:
            return
        self._file_data = files
        body = self.query_one("#diff-body", ModalScroll)
        await self.query_one("#diff-loading", EmptyState).remove()
        if not self._file_data:
            is_clean = diff_text.strip() in {"", "No local changes found."}
            self.query_one("#diff-file-counter", Static).update("0 files")
            await body.mount(EmptyState(
                "Working tree is clean" if is_clean else "Diff unavailable",
                diff_text.strip() or "There are no uncommitted changes to review.",
            ))
            return
        self._cards = [
            DiffFileCard(path, file_body, patch=patch)
            for (path, file_body), patch in zip(files, patches)
        ]
        for start in range(0, len(self._cards), CARD_MOUNT_BATCH):
            await body.mount_all(self._cards[start:start + CARD_MOUNT_BATCH])
            if start == 0:
                self._show_file(0, scroll=False)
            if not self.is_attached:
                return
            if start + CARD_MOUNT_BATCH < len(self._cards):
                await asyncio.sleep(0)

    def on_key(self, event: events.Key) -> None:
        actions = {
            "n": self.action_next_file,
            "p": self.action_previous_file,
            "enter": self.action_toggle_collapse,
        }
        action = actions.get(event.key)
        if action is not None:
            event.stop()
            action()

    def _show_file(self, index: int, *, scroll: bool = True) -> None:
        if not self._cards:
            return
        for card in self._cards:
            card.remove_class("selected")
            card.add_class("inactive")
        self._file_index = index % len(self._cards)
        card = self._cards[self._file_index]
        card.remove_class("inactive")
        card.add_class("selected")
        path, _body = self._file_data[self._file_index]
        additions, deletions = card.additions, card.deletions
        self.query_one("#diff-path", Static).update(path)
        self.query_one("#diff-file-counter", Static).update(
            f"{self._file_index + 1} of {len(self._cards)} files"
        )
        self.query_one("#diff-total-stats", Static).update(
            Text.assemble(
                (f"+{additions}", "bold " + SYMPHONY_COLORS["string"]),
                ("  ", SYMPHONY_COLORS["muted"]),
                (f"−{deletions}", "bold " + SYMPHONY_COLORS["keyword"]),
            )
        )
        if scroll:
            card.scroll_visible(animate=False, top=True)

    def action_next_file(self) -> None:
        if self._cards:
            self._show_file(self._file_index + 1)

    def action_previous_file(self) -> None:
        if self._cards:
            self._show_file(self._file_index - 1)

    def action_toggle_collapse(self) -> None:
        if self._cards:
            self._cards[self._file_index].toggle_collapsed()


def _numbered_diff(body: str) -> Text:
    rendered = Text(no_wrap=True, overflow="crop")
    hunks = [match for line in body.splitlines() if (match := _HUNK_RE.match(line))]
    number_width = max(
        2,
        *(len(match.group(1)) for match in hunks),
        *(len(match.group(3)) for match in hunks),
    )
    old_line = new_line = 0

    for source in body.splitlines():
        match = _HUNK_RE.match(source)
        if match:
            old_line = int(match.group(1))
            new_line = int(match.group(3))
            rendered.append(" " * (number_width + 5), style=SYMPHONY_COLORS["muted"])
            rendered.append(source, style="bold " + SYMPHONY_COLORS["function"])
            rendered.append("\n")
            continue

        if source.startswith("+"):
            line_number = new_line
            new_line += 1
            marker = "+"
            style = SYMPHONY_COLORS["string"] + " on " + SYMPHONY_COLORS.get("diff_added", SYMPHONY_COLORS["surface"])
        elif source.startswith("-"):
            line_number = old_line
            old_line += 1
            marker = "-"
            style = SYMPHONY_COLORS["keyword"] + " on " + SYMPHONY_COLORS.get("diff_removed", SYMPHONY_COLORS["overlay"])
        elif source.startswith(" "):
            line_number = new_line
            old_line += 1
            new_line += 1
            marker = " "
            style = SYMPHONY_COLORS["foreground"]
        else:
            line_number = 0
            marker = " "
            style = SYMPHONY_COLORS["muted"]

        number = str(line_number) if line_number else ""
        gutter = f"{number:>{number_width}} {marker} │ "
        content = source[1:] if source[:1] in {"+", "-", " "} else source
        rendered.append(gutter + content, style=style)
        rendered.append("\n")

    if rendered.plain.endswith("\n"):
        rendered = rendered[:-1]
    return rendered
