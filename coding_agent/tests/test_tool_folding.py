"""Tool folding after Grok Build's scrollback.

Exploring calls fold under a counted header ("Read 3 files, Searched 1 pattern").
Every other call keeps a one-line card that opens in place. Past
``VISIBLE_ROWS`` rows in a run, the older rows fold behind a header that counts
them ("Edited 2 files, Ran 1 command").
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from coding_agent.tui.app import CodingAgentApp
from coding_agent.tui.process import RunFold
from coding_agent.tui.tools import VISIBLE_ROWS, ToolCallRecord
from coding_agent.tui.transcript import Notice, split_notice
from coding_agent.tui.widgets.bash import BashToolWidget
from coding_agent.tui.widgets.call import (
    CompletedRunSummary,
    NoticeSnapshot,
    ToolCallSummary,
    ToolCallWidget,
    snapshot_from_call,
)
from coding_agent.tui.widgets.modal import ToolCallModal
from coding_agent.tui.widgets.patch import PatchDiffWidget


def _app(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> CodingAgentApp:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    return CodingAgentApp(workspace=tmp_path)


def _read(app: CodingAgentApp, call_id: str, path: str) -> None:
    app.add_tool(call_id, "read_file")
    app.update_tool(call_id, arguments={"path": path}, status="running")
    app.update_tool(call_id, status="done", result="ok")


def _edit(app: CodingAgentApp, call_id: str, path: str) -> None:
    app.add_tool(call_id, "patch")
    app.update_tool(call_id, arguments={"path": path, "old_str": "a\n", "new_str": "b\n"}, status="running")
    app.update_tool(call_id, status="done", result=f"patched {path} at line 1")


def _run_command(app: CodingAgentApp, call_id: str, command: str) -> None:
    app.add_tool(call_id, "bash")
    app.update_tool(call_id, arguments={"command": command}, status="running")
    app.update_tool(call_id, status="done", result="ok")


def test_reads_fold_under_one_counted_header_and_actions_keep_cards(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    app = _app(monkeypatch, tmp_path)

    async def run() -> None:
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            _read(app, "r1", "src/app.py")
            _read(app, "r2", "src/app.py")
            _read(app, "r3", "src/loader.py")
            _edit(app, "e1", "src/app.py")
            _read(app, "r4", "src/app.py")
            await pilot.pause()

            groups = list(app.query(ToolCallSummary))
            assert [group.call_ids for group in groups] == [["r1", "r2", "r3"], ["r4"]]
            assert groups[0].render().plain == "Read 2 files"
            assert not groups[0].is_expanded
            assert [card.call_id for card in app.query(PatchDiffWidget)] == ["e1"]

    asyncio.run(run())


def test_a_long_run_folds_its_older_rows_behind_a_counted_header(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    app = _app(monkeypatch, tmp_path)

    async def run() -> None:
        async with app.run_test(size=(120, 60)) as pilot:
            await pilot.pause()
            _run_command(app, "c0", "uv run ruff check .")
            _edit(app, "e0", "src/a.py")
            for index in range(1, VISIBLE_ROWS + 1):
                _edit(app, f"e{index}", f"src/{index}.py")
            await pilot.pause()

            fold = app.query_one(RunFold)
            cards = list(app.query(ToolCallWidget))
            hidden = [card.call_id for card in cards if not card.display]
            assert hidden == ["c0", "e0"]
            assert fold.render().plain == "2 earlier steps  show"
            assert fold.region.y < cards[0].region.y or not cards[0].display

            fold.toggle()
            await pilot.pause()
            assert all(card.display for card in app.query(ToolCallWidget))
            assert fold.render().plain == "Hide 2 earlier steps"

            app.set_assistant("Done.", new=True)
            await pilot.pause()
            _edit(app, "after", "src/z.py")
            await pilot.pause()
            assert len(app.query(RunFold)) == 1

    asyncio.run(run())


def test_the_run_summary_takes_every_action_and_drops_the_fold(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    app = _app(monkeypatch, tmp_path)

    async def run() -> None:
        async with app.run_test(size=(120, 60)) as pilot:
            await pilot.pause()
            assert app._presenter is not None
            app._presenter.handle("run_started", {"run_id": "r"})
            for index in range(VISIBLE_ROWS + 2):
                _edit(app, f"e{index}", f"src/{index}.py")
            app.add_tool("w1", "write_file")
            app.update_tool("w1", arguments={"path": "notes.md", "content": "x"}, status="running")
            app.update_tool("w1", status="done", result="wrote notes.md")
            app._presenter.handle("run_completed", {"output_text": "Edited the files."})
            await pilot.pause()

            assert not list(app.query(RunFold))
            assert not list(app.query(PatchDiffWidget))
            summary = app.query_one(CompletedRunSummary)
            assert summary.call_ids == [f"e{index}" for index in range(VISIBLE_ROWS + 2)] + ["w1"]

    asyncio.run(run())


def test_a_card_opens_in_place_and_o_opens_its_details(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    app = _app(monkeypatch, tmp_path)

    async def run() -> None:
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            _run_command(app, "c1", "pytest -q")
            await pilot.pause()
            card = app.query_one(BashToolWidget)
            header = card.query_one(".bash-tool-header")
            header.focus()
            await pilot.press("enter")
            await pilot.pause()
            assert not card.collapsed
            await pilot.press("o")
            await pilot.pause()
            assert isinstance(app.screen, ToolCallModal)

    asyncio.run(run())


def test_a_folded_row_reopens_its_details_from_its_record(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    app = _app(monkeypatch, tmp_path)
    snapshot = snapshot_from_call(
        call_id="old",
        tool_name="patch",
        arguments={"path": "src/app.py", "old_str": "old\n", "new_str": "new\n"},
        status="done",
        result="patched src/app.py at line 4 (1 replacement(s), +0 bytes)",
    )
    running = snapshot_from_call(call_id="live", tool_name="read_file", arguments={"path": "a.py"}, status="running")
    assert snapshot.record is not None and running.record is None

    async def run() -> None:
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            group = ToolCallSummary((snapshot, running), expanded=True)
            app.mount_transcript(group)
            await pilot.pause()
            assert group.open_call(1) is False
            assert group.open_call(0)
            await pilot.pause()
            assert isinstance(app.screen, ToolCallModal)
            body = app.screen.query_one("#tool-detail")
            detail = "\n".join(body.render_line(y).text for y in range(body.size.height))
            assert "+ new" in detail and "- old" in detail

    asyncio.run(run())


def test_details_show_the_request_once_with_status_facts(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    app = _app(monkeypatch, tmp_path)

    async def run() -> None:
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            app.add_tool("c1", "bash")
            app.update_tool("c1", arguments={"command": "uv run ruff check src", "timeout": 60}, status="running")
            app.update_tool("c1", status="failed", result="Found 1 error.")
            await pilot.pause()
            app._tools["c1"].open_detail()
            await pilot.pause()
            screen = app.screen
            assert isinstance(screen, ToolCallModal)
            assert str(screen.query_one("#content-title").render()).startswith(" FAILED   Bash")
            assert "timeout 60s" in str(screen.query_one("#tool-meta").render())
            assert str(screen.query_one("#tool-command").render()) == "$ uv run ruff check src"

            def body() -> str:
                detail = screen.query_one("#tool-detail")
                return "\n".join(detail.render_line(y).text for y in range(detail.size.height))

            assert screen.view_name == "Output"
            assert "Found 1 error." in body() and "ruff check" not in body()
            await pilot.press("tab")
            await pilot.pause()
            assert screen.view_name == "Command"
            await pilot.press("3")
            await pilot.pause()
            assert screen.view_name == "Arguments"
            assert '"timeout": 60' in body()
            tabs = screen.query_one("#detail-tabs")
            line = tabs.render_line(0).text
            await pilot.click(tabs, offset=(line.index("Output") + 1, 0))
            await pilot.pause()
            assert screen.view_name == "Output"

    asyncio.run(run())


def test_diff_gutter_counts_file_lines_from_the_hunk() -> None:
    from coding_agent.tui.tools import diff_view
    from rich.console import Console

    console = Console(width=60, record=True, color_system=None)
    console.print(diff_view(["@@ -40,2 +40,3 @@", " keep", "-old", "+new", "+newer"]))
    lines = [line.rstrip() for line in console.export_text().splitlines()]
    assert lines[1:] == ["40 40   keep", "41    - old", "   41 + new", "   42 + newer"]


def test_split_view_pairs_each_removed_line_with_its_replacement() -> None:
    from coding_agent.tui.tools import split_diff_view
    from rich.console import Console

    console = Console(width=70, record=True, color_system=None)
    console.print(split_diff_view(["@@ -40,3 +40,4 @@", " keep", "-old one", "+new one", "+new two", " tail"]))
    rows = [" ".join(line.split()) for line in console.export_text().splitlines()[1:]]
    assert rows == [
        "40 keep │ 40 keep",
        "41 old one │ 41 new one",
        "│ 42 new two",
        "42 tail │ 43 tail",
    ]


def test_read_numbers_come_off_so_the_gutter_is_the_only_count() -> None:
    from coding_agent.tools.read_file import numbered_text
    from coding_agent.tui.tools import lexer_for_path, strip_line_numbers

    text = numbered_text(["import os\n", "x = 1|2\n"], 40) + "\n<output truncated at 9 bytes; read again with offset=42 to continue>"
    assert strip_line_numbers(text) == (
        40,
        "import os\nx = 1|2",
        "<output truncated at 9 bytes; read again with offset=42 to continue>",
    )
    assert strip_line_numbers("plain text") == (1, "plain text", "")
    assert lexer_for_path("src/run/cli.py") == "python"
    assert lexer_for_path("Makefile") == "make"
    assert lexer_for_path("notes.unknownext") == "text"


def test_a_read_drawer_numbers_lines_once_from_the_offset(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from coding_agent.tools.read_file import numbered_text
    from rich.syntax import Syntax

    app = _app(monkeypatch, tmp_path)

    async def run() -> None:
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            record = ToolCallRecord(
                call_id="r1",
                tool_name="read_file",
                arguments={"path": "src/cli.py", "offset": 7, "limit": 50},
                result=numbered_text(["import sys\n", "print(sys.argv)\n"], 7),
            )
            card = record.widget(tmp_path)
            [view] = card.detail_rows()
            assert isinstance(view, Syntax)
            assert view.lexer is not None and view.lexer.name == "Python"
            assert view.start_line == 7 and "|" not in view.code
            assert str(card.detail_request()) == "src/cli.py  lines 7–8"
            assert card.detail_plain() == "src/cli.py\n\nimport sys\nprint(sys.argv)"
            app.push_screen(ToolCallModal(card))
            await pilot.pause()
            detail = app.screen.query_one("#tool-detail")
            rendered = [detail.render_line(y).text.strip() for y in range(detail.size.height)]
            assert rendered[:2] == ["7 import sys", "8 print(sys.argv)"]

    asyncio.run(run())


def test_the_drawer_takes_its_colours_from_the_theme_and_follows_a_switch(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from coding_agent.tui.theme import SYMPHONY_COLORS, ThemePalette, base_palette
    from rich.console import Console
    from textual.color import Color

    app = _app(monkeypatch, tmp_path)
    light = ThemePalette(name="light", colors=base_palette("light"), ansi=False)
    record = ToolCallRecord(
        call_id="e1",
        tool_name="patch",
        arguments={"path": "src/app.py", "old_str": "x = 1\n", "new_str": "x = 'two'\n"},
        result="patched src/app.py at line 3",
    )

    def string_colour_in(card: ToolCallWidget) -> bool:
        console = Console(width=80, record=True, color_system="truecolor")
        console.print(*card.detail_rows())
        return SYMPHONY_COLORS["string"].lower() in console.export_html(inline_styles=True).lower()

    async def run() -> None:
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            card = record.widget(tmp_path)
            app.push_screen(ToolCallModal(card))
            await pilot.pause()
            pane = app.screen.query_one("#content-pane")
            assert pane.styles.background == Color.parse(SYMPHONY_COLORS["background"])
            assert string_colour_in(card)
            try:
                app.show_theme(light)
                await pilot.pause()
                assert pane.styles.background == Color.parse(light.colors["background"])
                assert string_colour_in(card)
            finally:
                app.show_theme(None)

    asyncio.run(run())


@pytest.mark.parametrize(
    ("text", "expected_label", "expected_detail", "glyph"),
    [
        ("Approvals · always allow", "Approvals", "always allow", "◈"),
        (
            "Background job j1 exited 0 · continuing automatically",
            "Background job",
            "j1 exited 0 · continuing automatically",
            "↻",
        ),
        (
            "Subagent Explorer completed · Ctrl+G to inspect",
            "Subagent",
            "Explorer completed · Ctrl+G to inspect",
            "↳",
        ),
        ("MCP · linear connected · 3 tools", "MCP", "linear connected · 3 tools", "◇"),
        ("auto-approved bash · always allow", "Approved", "bash · always allow", "✓"),
        ("Plain status line", "", "Plain status line", "·"),
    ],
)
def test_notice_renders_category_glyph_tag_and_detail(
    text: str, expected_label: str, expected_detail: str, glyph: str
) -> None:
    assert split_notice(text) == (expected_label, expected_detail)
    notice = Notice(text)
    rendered = Notice._format_notice(text, "info")
    assert notice.message_text == text
    assert notice.archive_text() == text
    assert rendered.plain.startswith(glyph)
    if expected_label:
        assert expected_label in rendered.plain
        assert expected_detail in rendered.plain


def test_run_notices_fold_into_completed_run_summary_while_errors_remain(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    app = _app(monkeypatch, tmp_path)

    async def run() -> None:
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            assert app._presenter is not None
            app._busy = True
            app._presenter.handle("run_started", {"run_id": "r-notices"})
            _read(app, "r1", "src/app.py")
            app._presenter.handle("config_changed", {"approvals": {"mode": "always_allow"}})
            app._presenter.handle(
                "inbox_item_received",
                {
                    "kind": "job",
                    "source_id": "job-42",
                    "wake": True,
                    "durable": True,
                    "payload": {"status": "exit", "exit_code": 0},
                },
            )
            app.add_notice("Subagent Explorer completed · Ctrl+G to inspect")
            app.add_notice("MCP · linear connected · 3 tools")
            app.add_notice("MCP · gh failed: HTTP 500", "warning")
            app.add_notice("Inbox claim failed · schema mismatch", "error")
            await pilot.pause()

            assert app._process is not None
            assert len(list(app._process.query(Notice))) == 6

            app._presenter.handle("run_completed", {"output_text": "All done."})
            await pilot.pause()

            remaining = [notice.message_text for notice in app._process.query(Notice)]
            assert remaining == ["Inbox claim failed · schema mismatch"]

            summary = app.query_one(CompletedRunSummary)
            notice_entries = [entry for entry in summary.entries if isinstance(entry, NoticeSnapshot)]
            assert [entry.text for entry in notice_entries] == [
                "Approvals · always allow",
                "Background job job-42 exited 0 · continuing automatically",
                "Subagent Explorer completed · Ctrl+G to inspect",
                "MCP · linear connected · 3 tools",
                "MCP · gh failed: HTTP 500",
            ]

            summary.toggle()
            await pilot.pause()
            expanded = summary.render().plain
            assert "Approvals always allow" in expanded
            assert "Background job job-42 exited 0 · continuing automatically" in expanded
            assert "Subagent Explorer completed · Ctrl+G to inspect" in expanded
            assert "MCP linear connected · 3 tools" in expanded
            assert "MCP gh failed: HTTP 500" in expanded

    asyncio.run(run())


def test_cancelling_a_run_stops_all_running_widget_animations(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from coding_agent.tui.widgets.image import GenerateImageWidget

    app = _app(monkeypatch, tmp_path)

    async def run() -> None:
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            assert app._presenter is not None
            app._presenter.handle("run_started", {"run_id": "r-cancel"})
            await pilot.pause()

            app.add_tool("s1", "search")
            app.update_tool(
                "s1",
                arguments={"query": "CHANGELOG", "activity": {"verb": "Inspecting", "reason": "Check history"}},
                status="running",
            )
            app.add_tool("b1", "bash")
            app.update_tool("b1", arguments={"command": "sleep 10"}, status="running")
            app.append_tool_output("b1", "still working\n")

            app.add_tool("img1", "generate_image")
            app.update_tool("img1", arguments={"path": "out.png", "prompt": "a cat"}, status="running")

            app.add_tool("r1", "read_file")
            app.update_tool(
                "r1",
                arguments={"path": "README.md", "activity": {"verb": "Reading", "reason": "Read docs"}},
                status="running",
            )
            await pilot.pause()

            groups = list(app.query(ToolCallSummary))
            assert len(groups) == 2
            assert all(group.running for group in groups)
            assert all(group._shimmer_timer is not None for group in groups)

            bash_card = app.query_one(BashToolWidget)
            assert bash_card.status == "running"
            assert bash_card._tail.display

            image_card = app.query_one(GenerateImageWidget)
            assert image_card.status == "running"
            assert image_card.collapsed

            app._presenter.handle("run_cancelled", {"reason": "user_cancel"})
            await pilot.pause()

            for group in groups:
                assert not group.running
                assert group._shimmer_timer is None
                assert all(call.status == "cancelled" for call in group.calls)
                assert not group.has_class("has-failures")
                rendered = group.render()
                assert "failed" not in rendered.plain
                assert str(rendered.spans[0].style) == "bold #8ab4cf"

            assert bash_card.status == "cancelled"
            assert bash_card.has_class("status-cancelled")
            assert not bash_card.has_class("status-failed")
            assert not bash_card._tail.display

            assert image_card.status == "cancelled"
            assert image_card.collapsed
            assert not image_card.open_preview()

            assert "s1" not in app._tools
            assert "r1" not in app._tools

            bash_card.open_detail()
            await pilot.pause()
            assert isinstance(app.screen, ToolCallModal)
            assert str(app.screen.query_one("#content-title").render()).startswith(" CANCELLED   Bash")

    asyncio.run(run())


def test_completed_run_settles_orphaned_live_calls_before_folding(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    app = _app(monkeypatch, tmp_path)

    async def run() -> None:
        async with app.run_test(size=(120, 40)) as pilot:
            await pilot.pause()
            assert app._presenter is not None
            app._presenter.handle("run_started", {"run_id": "r-complete"})
            app.add_tool("r1", "read_file")
            app.update_tool("r1", arguments={"path": "README.md"}, status="running")
            app.add_tool("b1", "bash")
            app.update_tool("b1", arguments={"command": "sleep 5"}, status="running")
            await pilot.pause()

            app._presenter.handle("run_completed", {"output_text": "Done."})
            await pilot.pause()

            summary = app.query_one(CompletedRunSummary)
            assert not summary.running
            assert summary._shimmer_timer is None
            assert summary.call_ids == ["r1", "b1"]
            assert all(call.status == "cancelled" for call in summary.calls)
            assert not summary.has_class("has-failures")
            assert "r1" not in app._tools
            assert "b1" not in app._tools

    asyncio.run(run())
