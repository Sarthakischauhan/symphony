
from __future__ import annotations

import asyncio
import base64
import io
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from addon_fakes import no_user_addons
from coding_agent.addons.persistence.jsonl import JsonlPersistence, SessionSummary
from coding_agent.agent import CodingAgent
from coding_agent.commands.catalog import (
    EFFORT_CATALOG,
    SLASH_COMMANDS,
    ModelOption,
    command_matches,
    effort_matches,
    effort_options_for_model,
    find_personality,
    model_matches,
    model_supports_effort,
    personality_matches,
)
from coding_agent.config.config import ApprovalConfig, CodingAgentConfig, LearningConfig
from coding_agent.tui.app import CodingAgentApp
from coding_agent.tui.base import ContentModal
from coding_agent.tui.blocks import Block
from coding_agent.tui.chrome import (
    ComposerOverlay,
    SessionChrome,
    TopBar,
    cache_hit_percent,
    context_percent,
    display_workspace_path,
    footer_hint,
    footer_segments,
    read_git_branch,
    render_footer,
    topbar_text,
)
from coding_agent.tui.composer import PromptInput, QueuedPrompt, SlashMenu
from coding_agent.tui.events import ControlPlaneEvent, RunMetrics, UiRunState
from coding_agent.tui.history import load_session_history
from coding_agent.tui.images import (
    ImageAttachment,
    ImageModal,
    build_user_content,
    display_from_content,
    dropped_image_paths,
    image_summary,
)
from coding_agent.tui.process import ReasoningHeader, ReasoningWidget, RunProcess, ThinkingStatus
from coding_agent.tui.screens.diff import DiffFileCard, DiffModal
from coding_agent.tui.screens.files import (
    WorkspaceFileIndex,
    active_file_mention,
    complete_file_mention,
    file_matches,
)
from coding_agent.tui.screens.modals import ContextModal
from coding_agent.tui.screens.resume import ResumeApp, SessionOption, load_session_options
from coding_agent.tui.sink import TextualEventSink
from coding_agent.tui.subagents import SubagentRecord, SubagentScreen, SubagentWidget
from coding_agent.tui.syntax import SYMPHONY_CODE_THEME
from coding_agent.tui.theme import SYMPHONY_COLORS, PaletteVariables, themed_markdown
from coding_agent.tui.tools import header_target, tool_detail, tool_header_text
from coding_agent.tui.transcript import AssistantMessage, LazyRow, TranscriptScroll, UserMessage, clip_text
from coding_agent.tui.widgets.bash import BashToolWidget
from coding_agent.tui.widgets.call import (
    CompletedRunSummary,
    ThoughtSnapshot,
    ToolCallSummary,
    ToolCallWidget,
    make_tool_widget,
)
from coding_agent.tui.widgets.image import GenerateImageWidget
from coding_agent.tui.widgets.modal import ToolCallModal
from coding_agent.tui.widgets.patch import PatchDiffWidget, diff_stats
from core_ai.types import Message, StreamEvent
from fake_inbox import FakeInbox
from fake_mcp import mcp_fields
from rich.console import Console, Group
from rich.style import Style
from rich.text import Text
from textual import events
from textual.app import App
from textual.containers import VerticalScroll
from textual.geometry import Offset
from textual.selection import Selection
from textual.widget import Widget
from textual.widgets import OptionList, Static

from core_harness import (
    COMPACTED_CONTEXT_MARK,
    HarnessResult,
    InboxItem,
    build_context_report,
    estimate_prompt_tokens,
)


def _static_text(widget: Static) -> str:
    console = Console(width=200, record=True, file=io.StringIO())
    console.print(widget.content)
    return console.export_text()

def test_tui_escape_cancels_busy_run_and_restores_composer(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    app = CodingAgentApp(workspace=tmp_path)

    async def _run() -> None:
        async with app.run_test() as pilot:
            await pilot.pause()
            app._busy = True
            prompt = app.query_one("#prompt")
            prompt.disabled = True
            await pilot.press("escape")
            await pilot.pause()
            assert not app.sink.cancelled
            await pilot.press("escape")
            await pilot.pause()
            assert app.sink.cancelled
            assert app.sink.cancel_reason == "user_cancel"
            assert not prompt.disabled
            assert prompt.has_focus

    asyncio.run(_run())


def test_shift_enter_inserts_newline(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    app = CodingAgentApp(workspace=tmp_path)

    async def run() -> None:
        async with app.run_test() as pilot:
            await pilot.pause()
            prompt = app.query_one("#prompt", PromptInput)
            prompt.focus()
            await pilot.press("a", "shift+enter", "b")
            assert prompt.text == "a\nb"

    asyncio.run(run())


def test_tui_escape_stops_in_flight_turn(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    app = CodingAgentApp(workspace=tmp_path)

    async def _run() -> None:
        async with app.run_test() as pilot:
            await pilot.pause()

            class FakeAgent:
                user_addons = no_user_addons()
                learning_store = None
                async def shutdown(self) -> None:
                    return None

                harness = SimpleNamespace(child_tasks={}, model_id="", shutdown_children=_no_children, inbox=FakeInbox(), submit=_no_submit)
                async def run(self, user_input: str, **kwargs: object) -> HarnessResult:
                    del user_input, kwargs
                    await asyncio.sleep(30)
                    return HarnessResult(output_text="late", messages=[])

            app._agent = FakeAgent()  # type: ignore[assignment]
            app._busy = True
            app.run_agent("hang")
            await pilot.pause()
            await pilot.press("escape", "escape")
            for _ in range(20):
                await pilot.pause()
                if not app._busy:
                    break
            else:
                raise AssertionError("escape did not stop the in-flight turn")

    asyncio.run(_run())


def test_tui_quit_cancels_pending_learning(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    app = CodingAgentApp(workspace=tmp_path)
    cancelled: list[str] = []

    class FakeLearning:
        def cancel(self) -> None:
            cancelled.append("cancel")

        async def shutdown(self) -> None:
            cancelled.append("shutdown")

    class FakeAgent:
        user_addons = no_user_addons()
        learning_store = None
        harness = SimpleNamespace(child_tasks={}, model_id="", shutdown_children=_no_children, inbox=FakeInbox(), submit=_no_submit)
        learning_loop = FakeLearning()

        async def shutdown(self) -> None:
            await self.learning_loop.shutdown()

    async def _run() -> None:
        async with app.run_test() as pilot:
            await pilot.pause()
            app._agent = FakeAgent()  # type: ignore[assignment]
            app.action_quit()
            await app.on_unmount()
            assert cancelled == ["cancel", "shutdown"]

    asyncio.run(_run())


def test_tui_offline_without_provider_still_renders(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    monkeypatch.delenv("XAI_API_KEY", raising=False)
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    monkeypatch.delenv("AI_GATEWAY_API_KEY", raising=False)
    monkeypatch.delenv("VERCEL_AI_GATEWAY_API_KEY", raising=False)
    app = CodingAgentApp(workspace=tmp_path)

    async def _run() -> None:
        async with app.run_test() as pilot:
            await pilot.pause()
            assert app._agent is None
            assert app.query_one("#transcript") is not None
            assert app.query_one("#composer") is not None
            assert app.query_one("#prompt") is not None
            assert app.query_one("#status") is not None

    asyncio.run(_run())


def test_markdown_code_theme_matches_tui_surface() -> None:
    background = SYMPHONY_CODE_THEME.get_background_style().bgcolor
    assert background is not None
    assert background.get_truecolor().hex == "#0a0a0a"


def test_display_workspace_path_collapses_home(tmp_path: Path) -> None:
    home = tmp_path / "home"
    project = home / "src" / "symphony"
    project.mkdir(parents=True)
    assert display_workspace_path(project, home=home) == "~/src/symphony"
    assert display_workspace_path(home, home=home) == "~"
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    assert display_workspace_path(outside, home=home) == str(outside.resolve())


def test_read_git_branch_reads_head_without_git_binary(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    (repo / ".git" / "HEAD").write_text("ref: refs/heads/feat/chrome\n", encoding="utf-8")
    nested = repo / "coding_agent" / "src"
    nested.mkdir(parents=True)
    assert read_git_branch(repo) == "feat/chrome"
    assert read_git_branch(nested) == "feat/chrome"

    (repo / ".git" / "HEAD").write_text("0123456789abcdef0123456789abcdef01234567\n", encoding="utf-8")
    assert read_git_branch(repo) == "0123456"

    worktree = tmp_path / "worktree"
    worktree.mkdir()
    (worktree / ".git").write_text(f"gitdir: {repo / '.git'}\n", encoding="utf-8")
    (repo / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    assert read_git_branch(worktree) == "main"

    plain = tmp_path / "plain"
    plain.mkdir()
    assert read_git_branch(plain) == ""


def test_topbar_text_joins_branch_and_model_with_airy_gap() -> None:
    line = topbar_text(branch="main", model="gpt-5.6")
    assert line.plain == "⎇ main    gpt-5.6"
    prefixed = topbar_text(branch="main", model="anthropic:claude-sonnet-5")
    assert prefixed.plain == "⎇ main    claude-sonnet-5"
    assert topbar_text().plain == ""


def test_topbar_renders_branch_and_right_aligned_model(
    tmp_path: Path,
) -> None:
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")

    async def _run() -> None:
        app = CodingAgentApp(workspace=tmp_path, model_id="anthropic:claude-sonnet-5")
        async with app.run_test() as pilot:
            await pilot.pause()
            topbar = app.query_one(TopBar)
            topbar.set_context(tmp_path, "anthropic:claude-sonnet-5")
            rendered = _render_plain(topbar.content, width=80).rstrip("\n")
            assert "⎇ main" in rendered
            assert "claude-sonnet-5" in rendered
            assert "✶" not in rendered
            assert "anthropic:" not in rendered
            assert display_workspace_path(tmp_path) not in rendered

    asyncio.run(_run())


def test_topbar_rebudgets_columns_after_terminal_resize(tmp_path: Path) -> None:
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "HEAD").write_text(
        "ref: refs/heads/feature/responsive-chrome\n",
        encoding="utf-8",
    )
    app = CodingAgentApp(workspace=tmp_path, model_id="anthropic:claude-sonnet-5")

    async def _run() -> None:
        async with app.run_test(size=(90, 30)) as pilot:
            await pilot.resize_terminal(32, 30)
            await pilot.pause()
            topbar = app.query_one(TopBar)
            rendered = _render_plain(topbar.content, width=26).rstrip("\n")
            assert "respons" in rendered
            assert "feature" not in rendered
            assert "claude" in rendered
            assert "anthropic" not in rendered
            assert len(rendered) <= 26

    asyncio.run(_run())


def test_topbar_shows_lab_mark_instead_of_auth_emoji(
    tmp_path: Path,
) -> None:
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")

    async def _run() -> None:
        app = CodingAgentApp(workspace=tmp_path, model_id="grok:grok-4-fast")
        async with app.run_test(size=(90, 30)) as pilot:
            await pilot.pause()
            topbar = app.query_one(TopBar)
            topbar.set_context(
                tmp_path,
                "grok:grok-4-fast",
                auth="👤 signed in",
            )
            rendered = _render_plain(topbar.content, width=80).rstrip("\n")
            assert "👤" not in rendered
            assert "signed in" not in rendered
            assert "🔑" not in rendered
            assert rendered.rstrip().endswith("grok-4-fast")
            assert not rendered.rstrip().endswith("X grok-4-fast")
            assert "grok:" not in rendered
            topbar.set_background_tasks(2)
            counted = _render_plain(topbar.content, width=80).rstrip("\n")
            assert counted.rstrip().endswith("2 Background tasks    grok-4-fast")
            topbar.set_background_tasks(0)
            cleared = _render_plain(topbar.content, width=80).rstrip("\n")
            assert "Background" not in cleared
            assert cleared.rstrip().endswith("grok-4-fast")

            await pilot.click("#topbar", offset=(70, 0))
            await pilot.pause()
            assert any("offline" in str(notice.render()).lower() for notice in app.query(".notice"))

    asyncio.run(_run())


def test_clicking_the_cost_opens_the_model_breakdown(tmp_path: Path) -> None:
    async def _run() -> None:
        app = CodingAgentApp(workspace=tmp_path)
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause()
            app._ui_state.metrics.session_cost = 0.02
            app._ui_state.metrics.model_costs = {
                "openai:gpt-5.6-luna": 1.2,
                "openai:gpt-5.4-mini": 0.3,
            }
            app._set_status("")
            await pilot.click("#status", offset=(95, 0))
            await pilot.pause()
            assert app.screen.__class__.__name__ == "CostBreakdownScreen"
            text = _render_plain(app.screen.query_one("#cost-body").render(), width=60)
            assert "gpt-5.6-luna" in text and "$1.20" in text
            assert "gpt-5.4-mini" in text and "$0.30" in text
            assert "total" in text and "$1.50" in text

    asyncio.run(_run())


def test_topbar_artifacts_open_latest_version(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    opened: list[str] = []
    monkeypatch.setattr("coding_agent.tui.transcript.open_url", opened.append)

    async def _run() -> None:
        app = CodingAgentApp(workspace=tmp_path, model_id="grok:grok-4.7")
        async with app.run_test(size=(120, 30)) as pilot:
            await pilot.pause()
            first = tmp_path / "artifacts" / "abc" / "v1" / "image.png"
            latest = tmp_path / "artifacts" / "abc" / "v2" / "image.png"
            app.add_artifact("Image", "image · v1", first)
            app.add_artifact("Updated image", "image · v2", latest)
            await pilot.pause()
            from coding_agent.tui.transcript import ArtifactRow

            assert not app.query(ArtifactRow)
            topbar = app.query_one(TopBar)
            assert "1 artifact" in _render_plain(topbar.content, width=120)
            await pilot.click("#topbar", offset=(101, 0))
            await pilot.pause()
            assert app.screen.__class__.__name__ == "ArtifactsScreen"
            rows = list(app.screen.query(ArtifactRow))
            assert len(rows) == 1 and rows[0].path == latest
            await pilot.click(ArtifactRow)
            assert opened == [latest.as_uri()]

    asyncio.run(_run())


def test_footer_hint_switches_for_pending_question() -> None:
    assert footer_hint(question_pending=False) == "$0.00"
    assert footer_hint(question_pending=True) == "↵ approve   ↑↓ choose   esc deny"
    priced = RunMetrics(session_cost=0.042)
    assert footer_hint(question_pending=False, metrics=priced) == "$0.04"
    assert footer_hint(question_pending=True, metrics=priced) == "↵ approve   ↑↓ choose   esc deny"


def test_context_percent_prefers_reported_utilization() -> None:
    assert context_percent(RunMetrics()) is None
    assert context_percent(RunMetrics(context_limit=200_000)) == 0
    assert context_percent(RunMetrics(context_limit=200_000, tokens_used=130_000)) == 65
    assert context_percent(RunMetrics(context_limit=1000, context_left=250)) == 75
    assert context_percent(RunMetrics(utilization=0.654, context_limit=1)) == 65
    assert context_percent(RunMetrics(utilization=1.7)) == 100


def test_footer_segments_follow_mock_order() -> None:
    state = UiRunState(model_id="gpt-5.6")
    state.metrics = RunMetrics(context_limit=200_000, tokens_used=130_000)
    assert footer_segments(state, hint="esc cancel") == (
        "65% context",
        "130,000/200,000",
        "$0.00",
    )
    state.metrics.session_cost = 1.25
    assert footer_segments(state, hint="esc cancel")[-1] == "$1.25"
    offline = UiRunState()
    assert footer_segments(offline, hint="esc cancel") == (
        "context unknown",
        "—",
        "$0.00",
    )


def test_render_footer_shows_context_meter_and_right_aligned_hint() -> None:
    state = UiRunState(model_id="gpt-5.6")
    state.metrics = RunMetrics(context_limit=200_000, tokens_used=130_000)
    line = _render_plain(render_footer(state, hint="esc cancel"), width=80).rstrip("\n")
    assert line.startswith(
        "65% context   |   ████████████░░░░░░ 130,000/200,000"
    )
    assert line.endswith("$0.00")

    state.phase = "streaming"
    streaming = _render_plain(render_footer(state, hint="esc cancel"), width=100)
    assert streaming.lstrip().startswith("streaming")
    assert "65% context" in streaming


def test_cache_hit_rate_accumulates_like_opencode_and_survives_runs() -> None:
    state = UiRunState(model_id="claude-opus-4-5")
    assert cache_hit_percent(state.metrics) is None
    state.record_cache({"prompt_tokens": 1_000, "cache_read_tokens": None, "cache_write_tokens": None})
    assert cache_hit_percent(state.metrics) is None
    state.record_cache({"prompt_tokens": 10_000, "cache_read_tokens": 0, "cache_write_tokens": 8_000})
    assert cache_hit_percent(state.metrics) == 0
    state.record_cache({"prompt_tokens": 10_500, "cache_read_tokens": 8_000, "cache_write_tokens": 2_000})
    assert (state.metrics.cache_read_tokens, state.metrics.cacheable_tokens) == (8_000, 10_500)
    assert cache_hit_percent(state.metrics) == 76
    state.reset_for_run(model_id="claude-opus-4-5")
    assert cache_hit_percent(state.metrics) == 76
    state.restore_session(tokens_used=0, context_limit=None, costs={})
    assert cache_hit_percent(state.metrics) is None


def test_a_compaction_summary_request_does_not_lower_the_cache_rate() -> None:
    state = UiRunState(model_id="claude-opus-4-5")
    state.record_cache({"prompt_tokens": 10_000, "cache_read_tokens": 8_000, "cache_write_tokens": 0})
    assert (state.metrics.cache_read_tokens, state.metrics.cacheable_tokens) == (8_000, 10_000)
    assert cache_hit_percent(state.metrics) == 80
    state.record_cache({"purpose": "summary", "prompt_tokens": 150_000, "cache_read_tokens": 0})
    assert (state.metrics.cache_read_tokens, state.metrics.cacheable_tokens) == (8_000, 10_000)
    assert cache_hit_percent(state.metrics) == 80
    state.record_cache({"prompt_tokens": 20_000, "cache_read_tokens": 18_000, "cache_write_tokens": 0})
    assert (state.metrics.cache_read_tokens, state.metrics.cacheable_tokens) == (26_000, 30_000)
    assert cache_hit_percent(state.metrics) == 87


def test_usage_event_updates_footer_cache_rate_live() -> None:
    state = UiRunState(model_id="claude-opus-4-5")
    state.metrics = RunMetrics(context_limit=200_000, tokens_used=130_000)
    plain = _render_plain(render_footer(state, hint="esc cancel"), width=120)
    assert "cache" not in plain
    state.record_cache({"prompt_tokens": 4_000, "cache_read_tokens": 3_000, "cache_write_tokens": 0})
    line = _render_plain(render_footer(state, hint="esc cancel"), width=120).rstrip("\n")
    assert "130,000/200,000   |   75% cache" in line
    assert line.endswith("$0.00")
    narrow = _render_plain(render_footer(state, hint="esc cancel"), width=40).rstrip("\n")
    assert "65% context" in narrow
    assert "75% cache" not in narrow
    assert narrow.endswith("$0.00")
    state.set_model("openai:other")
    assert "cache" not in _render_plain(render_footer(state, hint="esc cancel"), width=120)
    state.record_cache({"model_id": "openai:other", "prompt_tokens": 4_000, "cache_read_tokens": 0})
    assert "0% cache" in _render_plain(render_footer(state, hint="esc cancel"), width=120)


def test_footer_separates_usage_from_hint_with_long_workspace() -> None:
    state = UiRunState(model_id="gpt-5.6")
    state.metrics = RunMetrics(context_limit=400_000, tokens_used=22_082)
    for width in (80, 120, 180):
        line = _render_plain(
            render_footer(state, hint="esc cancel", workspace="/long/workspace" * 20),
            width=width,
        ).rstrip("\n")
        assert "6% context" in line
        assert "22,082/400,000" in line
        assert line.rstrip().endswith("$0.00")


def test_footer_preserves_context_and_hint_at_narrow_widths() -> None:
    state = UiRunState(model_id="gpt-5.6")
    state.metrics = RunMetrics(context_limit=400_000, tokens_used=22_082)

    narrow = _render_plain(
        render_footer(state, hint="esc cancel", workspace="~/a/very/long/workspace"),
        width=30,
    ).rstrip("\n")
    medium = _render_plain(
        render_footer(state, hint="esc cancel", workspace="~/a/very/long/workspace"),
        width=60,
    ).rstrip("\n")

    assert "6% context" in narrow
    assert "22,082" not in narrow
    assert narrow.endswith("$0.00")
    assert "22,082/400,000" in medium
    assert medium.endswith("$0.00")


def test_composer_chrome_matches_mock(tmp_path: Path) -> None:
    async def _run() -> None:
        app = CodingAgentApp(workspace=tmp_path)
        async with app.run_test() as pilot:
            await pilot.pause()
            prompt = app.query_one("#prompt", PromptInput)
            assert prompt.placeholder == "Ask Symphony..."
            assert not app.query("#composer-mode")
            assert not app.query("#composer-hint")
            composer = app.query_one("#composer")
            assert composer.styles.border_top[0] == "round"
            assert "$0.00" in _footer_text(app)

            app._pending_question_id = "q-1"
            app._update_composer_hint()
            assert "esc cancel" in _footer_text(app)

    asyncio.run(_run())


def test_theme_edit_repaints_without_restart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from coding_agent.tui.theme import SYMPHONY_COLORS as shared
    from coding_agent.tui.theme import (
        apply_theme,
        load_theme,
        packaged_theme_path,
        user_theme_path,
    )

    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    home_theme = user_theme_path()
    home_theme.parent.mkdir(parents=True)
    home_theme.write_text(packaged_theme_path().read_text(encoding="utf-8"), encoding="utf-8")

    async def _run() -> None:
        app = CodingAgentApp(workspace=tmp_path)
        async with app.run_test() as pilot:
            await pilot.pause()
            assert app.query_one("#topbar").styles.background.hex == "#0A0A0A"
            home_theme.write_text(
                home_theme.read_text(encoding="utf-8").replace(
                    'background = "#0A0A0A"',
                    'background = "#123456"',
                    1,
                ),
                encoding="utf-8",
            )
            app._reload_theme_if_changed()
            await pilot.pause()
            assert shared["background"] == "#123456"
            assert app.query_one("#topbar").styles.background.hex == "#123456"
            assert app.query_one("#status").styles.background.hex == "#123456"

            home_theme.write_text("this is not toml", encoding="utf-8")
            app._reload_theme_if_changed()
            await pilot.pause()
            assert shared["background"] == "#123456"
            assert app.query_one("#topbar").styles.background.hex == "#123456"

    try:
        asyncio.run(_run())
    finally:
        apply_theme(load_theme(packaged_theme_path()))


def _render_plain(renderable: Any, *, width: int) -> str:
    import io

    from rich.console import Console

    console = Console(width=width, file=io.StringIO(), force_terminal=False, color_system=None)
    console.print(renderable)
    return console.file.getvalue()


def _built(rows: list[Any]) -> list[Any]:
    return [row.build() if isinstance(row, LazyRow) else row for row in rows]


def _thought_text(body: Widget) -> str:
    blocks = [block.render() for block in body.query(Block) if block.display]
    lines = _render_plain(Group(*blocks), width=400).splitlines()
    return "\n".join(line.rstrip() for line in lines).strip()


def _footer_text(app: App[Any]) -> str:
    return _render_plain(app.query_one("#status").content, width=120)


def test_themed_markdown_avoids_rich_monokai_default() -> None:
    from rich.markdown import Markdown

    bare = Markdown("```py\nprint(1)\n```")
    assert bare.code_theme == "monokai"

    themed = themed_markdown("```py\nprint(1)\n```")
    assert themed.code_theme is SYMPHONY_CODE_THEME
    assert themed.inline_code_theme is SYMPHONY_CODE_THEME


def test_pasted_prompt_is_compacted_without_changing_agent_input(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    app = CodingAgentApp(workspace=tmp_path)
    calls: list[str] = []

    class FakeAgent:
        user_addons = no_user_addons()
        learning_store = None
        async def shutdown(self) -> None:
            return None

        harness = SimpleNamespace(child_tasks={}, model_id="", shutdown_children=_no_children, inbox=FakeInbox(), submit=_no_submit)
        learning_loop = None

        async def run(self, user_input: str) -> HarnessResult:
            calls.append(user_input)
            return HarnessResult(output_text="", messages=[])

    prefix = "Can you help me with the error "
    pasted = "traceback line\n" * 90
    expected = (prefix + pasted).strip()

    async def _run() -> None:
        async with app.run_test() as pilot:
            await pilot.pause()
            app._agent = FakeAgent()  # type: ignore[assignment]
            prompt = app.query_one("#prompt", PromptInput)
            prompt.value = prefix
            prompt.cursor_position = len(prefix)
            prompt.post_message(events.Paste(pasted))
            await pilot.pause()

            assert prompt.value == f"{prefix}[{len(pasted):,} chars]"
            assert prompt.expanded_value() == prefix + pasted
            assert prompt.pasted_chunks == (pasted,)

            await pilot.press("ctrl+enter")
            await pilot.pause()

            assert calls == [expected]
            message = app.query_one(UserMessage)
            assert message._hidden_content == {"0": pasted.rstrip()}
            display = message._compact_content(expected, (pasted,))
            assert display.plain == f"{prefix}[{len(pasted.rstrip()):,} chars]"
            assert display.spans[0].style.meta["@click"] == "open_content('0')"

            message.action_open_content("0")
            await pilot.pause()
            modal = app.screen
            assert isinstance(modal, ContentModal)
            assert modal.query_one("#content-text", Static).content == pasted.rstrip()

    asyncio.run(_run())


def test_compact_paste_marker_opens_modal(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    app = CodingAgentApp(workspace=tmp_path)
    prefix = "Can you help "
    pasted = "failure details\n" * 40

    async def _run() -> None:
        async with app.run_test() as pilot:
            await pilot.pause()
            prompt = app.query_one("#prompt", PromptInput)
            prompt.value = prefix
            prompt.cursor_position = len(prefix)
            prompt.post_message(events.Paste(pasted))
            await pilot.pause()

            await pilot.click(prompt, offset=(len(prefix) + 2, 0))
            await pilot.pause()

            assert isinstance(app.screen, ContentModal)
            assert app.screen.query_one("#content-text", Static).content == pasted
            await pilot.press("escape")
            await pilot.pause()
            assert not isinstance(app.screen, ContentModal)

    asyncio.run(_run())


def test_dropped_image_becomes_clickable_chip(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    image_path = tmp_path / "shot.png"
    image_path.write_bytes(
        __import__("base64").b64decode(
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
        )
    )
    app = CodingAgentApp(workspace=tmp_path)
    calls: list[object] = []

    class FakeAgent:
        user_addons = no_user_addons()
        learning_store = None
        async def shutdown(self) -> None:
            return None

        learning_loop = None
        harness = SimpleNamespace(child_tasks={}, model_id="", shutdown_children=_no_children, inbox=FakeInbox(), submit=_no_submit)

        async def run(self, user_input: object) -> HarnessResult:
            calls.append(user_input)
            return HarnessResult(output_text="", messages=[])

    prefix = "What is in "
    expected_marker = "[Image 1]"

    async def _run() -> None:
        async with app.run_test() as pilot:
            await pilot.pause()
            app._agent = FakeAgent()  # type: ignore[assignment]
            prompt = app.query_one("#prompt", PromptInput)
            prompt.value = prefix
            prompt.cursor_position = len(prefix)
            prompt.post_message(events.Paste(f"{image_path}\n"))
            await pilot.pause()

            assert expected_marker in prompt.value
            assert prompt.images[0].filename == "shot.png"
            assert str(image_path) not in prompt.value

            await pilot.click(prompt, offset=(len(prefix) + 2, 0))
            await pilot.pause()
            assert isinstance(app.screen, ImageModal)
            title = app.screen.query_one("#image-title", Static).content
            title_text = title.plain if hasattr(title, "plain") else str(title)
            assert "shot.png" in title_text
            await pilot.press("escape")
            await pilot.pause()
            assert not isinstance(app.screen, ImageModal)

            await pilot.press("ctrl+enter")
            await pilot.pause()

            assert calls
            content = calls[0]
            assert isinstance(content, list)
            assert content[0] == {"type": "text", "text": prefix}
            assert content[1]["type"] == "image"
            assert content[1]["filename"] == "shot.png"
            message = app.query_one(UserMessage)
            display = message._compact_content(f"{prefix}{expected_marker} ", ())
            assert display.plain == f"{prefix}{expected_marker} "
            assert display.spans[0].style.meta["@click"] == "open_image('1')"

            message.action_open_image("1")
            await pilot.pause()
            assert isinstance(app.screen, ImageModal)

    asyncio.run(_run())


def test_image_drop_attaches_when_transcript_is_focused(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    image_path = tmp_path / "shot.png"
    image_path.write_bytes(
        base64.b64decode(
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
        )
    )
    app = CodingAgentApp(workspace=tmp_path)

    async def _run() -> None:
        async with app.run_test() as pilot:
            await pilot.pause()
            prompt = app.query_one("#prompt", PromptInput)
            transcript = app.query_one("#transcript")
            transcript.focus()
            await pilot.pause()
            assert not prompt.has_focus

            await app.on_event(events.Paste(f"{image_path}\n"))
            await pilot.pause()

            assert "[Image 1]" in prompt.value
            assert prompt.images[0].filename == "shot.png"
            assert prompt.has_focus is False

            await app.on_event(events.Paste("just a sentence"))
            await pilot.pause()
            assert "just a sentence" not in prompt.value
            assert len(prompt.images) == 1

    asyncio.run(_run())


def test_generate_image_tool_chip_opens_modal(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    image_path = tmp_path / "icon.png"
    image_path.write_bytes(
        __import__("base64").b64decode(
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
        )
    )
    app = CodingAgentApp(workspace=tmp_path)

    async def _run() -> None:
        async with app.run_test() as pilot:
            await pilot.pause()
            app.add_tool("img-1", "generate_image")
            app.update_tool(
                "img-1",
                arguments={"path": "icon.png", "prompt": "a red square"},
                status="running",
            )
            app.update_tool(
                "img-1",
                status="done",
                result="Wrote image icon.png (image/png, 70 bytes)\n[image:icon.png]",
            )

            await pilot.pause()
            widget = app._tools["img-1"]
            assert isinstance(widget, GenerateImageWidget)
            assert not widget.collapsed
            assert widget.open_preview()
            await pilot.pause()
            assert isinstance(app.screen, ImageModal)
            title = app.screen.query_one("#image-title", Static).content
            title_text = title.plain if hasattr(title, "plain") else str(title)
            assert "icon.png" in title_text
            await pilot.press("escape")
            await pilot.pause()
            assert not isinstance(app.screen, ImageModal)

    asyncio.run(_run())


def test_modal_escape_closes_when_scroll_has_focus(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    app = CodingAgentApp(workspace=tmp_path)

    async def _run() -> None:
        async with app.run_test() as pilot:
            await pilot.pause()
            app._busy = True
            app.push_screen(ContentModal("long content\n" * 50))
            await pilot.pause()
            scroll = app.screen.query_one("#content-body", VerticalScroll)
            scroll.focus()
            await pilot.press("escape")
            await pilot.pause()
            assert not isinstance(app.screen, ContentModal)
            assert app._busy and not app.sink.cancelled
            app._busy = False

    asyncio.run(_run())


def test_diff_modal_shows_file_names_and_change_stats(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(
        "coding_agent.tui.screens.diff.read_workspace_diff",
        lambda _workspace: (
            "diff --git a/src/app.py b/src/app.py\n"
            "--- a/src/app.py\n"
            "+++ b/src/app.py\n"
            "@@ -1 +1,2 @@\n"
            "-old\n"
            "+new\n"
            "+added\n"
        ),
    )
    app = CodingAgentApp(workspace=tmp_path)

    async def _run() -> None:
        async with app.run_test() as pilot:
            app.push_screen(DiffModal(tmp_path))
            await pilot.pause()
            await app.workers.wait_for_complete()
            await pilot.pause()

            card = app.screen.query_one(DiffFileCard)
            assert card.path == "src/app.py"
            assert (card.additions, card.deletions) == (2, 1)
            assert "src/app.py" in str(card.query_one(".diff-file-path").render())
            assert "+2" in str(card.query_one(".diff-file-stats").render())
            assert "−1" in str(card.query_one(".diff-file-stats").render())

    asyncio.run(_run())


def test_resume_app_selects_with_arrow_keys() -> None:
    sessions = [
        SessionOption("one", "2026-08-12T16:00:00+00:00", "First task", 3),
        SessionOption("two", "2026-08-11T16:00:00+00:00", "Second task", 7),
    ]
    app = ResumeApp(sessions)

    async def _run() -> None:
        async with app.run_test() as pilot:
            await pilot.press("down", "enter")
            await pilot.pause()
            assert app.return_value == "two"

    asyncio.run(_run())


def test_history_loader_returns_every_row_without_mounting() -> None:
    class Persistence:
        async def load_resume(self, *, session_id: str):
            messages = [
                Message(role="user", content="old task"),
                Message(role="assistant", content="old answer"),
                Message(role="user", content="latest task"),
                Message(role="assistant", content="latest answer"),
            ]
            return messages, messages

    class View:
        def __init__(self) -> None:
            self.mounted: list[Any] = []

        def add_notice(self, text: str, tone: str = "info") -> None:
            pass

        _tools: dict[str, Any] = {}
        is_running = True

        def reset_session_chrome(self, session: SessionChrome) -> None:
            pass

    agent = SimpleNamespace(
        artifacts=None,
        persistence=Persistence(),
        session_store=None,
        session_costs=lambda _session_id: {},
        session_id="session",
        harness=SimpleNamespace(
            model_id="model",
            state=SimpleNamespace(context_limit=lambda _: 100),
        ),
    )
    view = View()
    rows = _built(asyncio.run(load_session_history(agent, view)))

    assert [widget.message_text for widget in rows] == ["old task", "old answer", "latest task", "latest answer"]
    assert view.mounted == []


def test_uncollected_foreground_bash_stays_mountable() -> None:
    class Persistence:
        async def load_resume(self, *, session_id: str):
            messages = [
                Message(role="user", content="Run a command"),
                Message(
                    role="assistant",
                    content="",
                    tool_calls=[{"id": "bash-1", "function": {"name": "bash", "arguments": '{"command":"pwd"}'}}],
                ),
                Message(role="tool", content="ok", tool_call_id="bash-1"),
            ]
            return messages, messages

    class View:
        def __init__(self) -> None:
            self.mounted: list[Any] = []

        def add_notice(self, text: str, tone: str = "info") -> None:
            pass

        _tools: dict[str, Any] = {}
        is_running = True

        def reset_session_chrome(self, session: SessionChrome) -> None:
            pass

    agent = SimpleNamespace(
        artifacts=None,
        persistence=Persistence(),
        session_store=None,
        session_costs=lambda _session_id: {},
        session_id="session",
        harness=SimpleNamespace(model_id="model", state=SimpleNamespace(context_limit=lambda _: 100)),
    )
    view = View()
    view.mounted.extend(_built(asyncio.run(load_session_history(agent, view))))
    assert all(hasattr(widget, "id") for widget in view.mounted)


def test_history_hides_compaction_summary() -> None:
    class Persistence:
        async def load_resume(self, *, session_id: str):
            messages = await self.load_conversation(session_id=session_id)
            return messages, messages

        async def load_conversation(self, *, session_id: str) -> list[Message]:
            return [
                Message(role="user", content="Original task"),
                Message(role="user", content=f"{COMPACTED_CONTEXT_MARK}\nold context"),
                Message(role="assistant", content="Current answer"),
            ]

    class View:
        mounted: list[Any]

        def __init__(self) -> None:
            self.mounted = []

        def add_notice(self, text: str, tone: str = "info") -> None:
            pass

        _tools: dict[str, Any] = {}
        is_running = True

        def reset_session_chrome(self, session: SessionChrome) -> None:
            pass

    agent = SimpleNamespace(
        artifacts=None,
        persistence=Persistence(),
        session_store=None,
        session_costs=lambda _session_id: {},
        session_id="session",
        harness=SimpleNamespace(
            model_id="model",
            state=SimpleNamespace(context_limit=lambda _: 100),
        ),
    )
    view = View()
    view.mounted.extend(_built(asyncio.run(load_session_history(agent, view))))

    assert [type(widget).__name__ for widget in view.mounted] == [
        "UserMessage",
        "AssistantMessage",
    ]
    assert all(COMPACTED_CONTEXT_MARK not in str(widget.render()) for widget in view.mounted)


def test_history_uses_compacted_projection_for_context_metrics() -> None:
    archived = [
        Message(role="user", content="old prompt " * 100),
        Message(role="assistant", content="old answer " * 100),
    ]
    active = [
        Message(role="system", content="system"),
        Message(role="user", content=f"{COMPACTED_CONTEXT_MARK}\nsummary"),
        Message(role="user", content="current prompt"),
    ]

    class Persistence:
        async def load_resume(self, *, session_id: str):
            return (
                await self.load_transcript(session_id=session_id),
                await self.load_conversation(session_id=session_id),
            )

        async def load_transcript(self, *, session_id: str) -> list[Message]:
            return [*archived, active[-1]]

        async def load_conversation(self, *, session_id: str) -> list[Message]:
            return active

    class View:
        def __init__(self) -> None:
            self.metrics: tuple[int, int] | None = None

        def add_notice(self, text: str, tone: str = "info") -> None:
            pass

        _tools: dict[str, Any] = {}
        is_running = True

        def reset_session_chrome(self, session: SessionChrome) -> None:
            self.metrics = (session.tokens_used, session.context_limit)

    agent = SimpleNamespace(
        artifacts=None,
        persistence=Persistence(),
        session_store=None,
        session_costs=lambda _session_id: {},
        session_id="session",
        harness=SimpleNamespace(
            model_id="model",
            state=SimpleNamespace(context_limit=lambda _: 10_000),
        ),
    )
    view = View()
    asyncio.run(load_session_history(agent, view))

    assert view.metrics == (estimate_prompt_tokens(active), 10_000)


def test_history_resume_folds_tools_into_explored() -> None:
    tool_calls = [
        {
            "id": f"read-{index}",
            "function": {
                "name": "read_file",
                "arguments": json.dumps({"path": f"src/f{index}.py"}),
            },
        }
        for index in range(12)
    ]

    class Persistence:
        async def load_resume(self, *, session_id: str):
            messages = await self.load_conversation(session_id=session_id)
            return messages, messages

        async def load_conversation(self, *, session_id: str) -> list[Message]:
            messages = [
                Message(role="user", content="Inspect the files"),
                Message(role="assistant", content="Reading them.", tool_calls=tool_calls),
            ]
            messages.extend(
                Message(role="tool", content="ok", tool_call_id=f"read-{index}")
                for index in range(12)
            )
            return messages

    class View:
        def __init__(self) -> None:
            self.mounted: list[Any] = []

        def add_notice(self, text: str, tone: str = "info") -> None:
            pass

        _tools: dict[str, Any] = {}
        is_running = True

        def reset_session_chrome(self, session: SessionChrome) -> None:
            pass

    agent = SimpleNamespace(
        artifacts=None,
        persistence=Persistence(),
        session_store=None,
        session_costs=lambda _session_id: {},
        session_id="session",
        harness=SimpleNamespace(
            model_id="model",
            state=SimpleNamespace(context_limit=lambda _: 100),
        ),
    )
    view = View()
    view.mounted.extend(_built(asyncio.run(load_session_history(agent, view))))

    kinds = [type(widget).__name__ for widget in view.mounted]
    assert kinds[0] == "UserMessage"
    assert kinds[1] == "AssistantMessage"
    assert kinds[2:] == ["ToolCallSummary"]
    assert "ToolCallWidget" not in kinds
    summaries = [widget for widget in view.mounted if isinstance(widget, ToolCallSummary)]
    assert summaries[0].count == 12
    assert sum(summary.count for summary in summaries) == 12


def test_history_resume_splits_explored_on_interleaved_assistant_text() -> None:
    def _calls(prefix: str, count: int) -> list[dict[str, object]]:
        return [
            {
                "id": f"{prefix}-{index}",
                "function": {
                    "name": "read_file",
                    "arguments": json.dumps({"path": f"{prefix}{index}.py"}),
                },
            }
            for index in range(count)
        ]

    class Persistence:
        async def load_resume(self, *, session_id: str):
            messages = await self.load_conversation(session_id=session_id)
            return messages, messages

        async def load_conversation(self, *, session_id: str) -> list[Message]:
            messages = [
                Message(role="user", content="fix spacing"),
                Message(
                    role="assistant",
                    content="Inspecting the CSS for spacing issues.",
                    tool_calls=_calls("a", 3),
                ),
            ]
            messages.extend(
                Message(role="tool", content="ok", tool_call_id=f"a-{index}")
                for index in range(3)
            )
            messages.append(
                Message(
                    role="assistant",
                    content="The emoji width is the culprit.",
                    tool_calls=_calls("b", 5),
                )
            )
            messages.extend(
                Message(role="tool", content="ok", tool_call_id=f"b-{index}")
                for index in range(5)
            )
            messages.append(
                Message(role="assistant", content="Spacing is now correct.")
            )
            return messages

    class View:
        def __init__(self) -> None:
            self.mounted: list[Any] = []

        def add_notice(self, text: str, tone: str = "info") -> None:
            pass

        _tools: dict[str, Any] = {}
        is_running = True

        def reset_session_chrome(self, session: SessionChrome) -> None:
            pass

    agent = SimpleNamespace(
        artifacts=None,
        persistence=Persistence(),
        session_store=None,
        session_costs=lambda _session_id: {},
        session_id="session",
        harness=SimpleNamespace(
            model_id="model",
            state=SimpleNamespace(context_limit=lambda _: 100),
        ),
    )
    view = View()
    view.mounted.extend(_built(asyncio.run(load_session_history(agent, view))))

    kinds = [type(widget).__name__ for widget in view.mounted]
    assert kinds == [
        "UserMessage",
        "AssistantMessage",
        "ToolCallSummary",
        "AssistantMessage",
        "ToolCallSummary",
        "AssistantMessage",
    ]
    summaries = [widget for widget in view.mounted if isinstance(widget, ToolCallSummary)]
    assert [summary.count for summary in summaries] == [3, 5]
    texts = [
        widget.message_text
        for widget in view.mounted
        if isinstance(widget, AssistantMessage)
    ]
    assert texts == [
        "Inspecting the CSS for spacing issues.",
        "The emoji width is the culprit.",
        "Spacing is now correct.",
    ]


def test_session_cost_accumulates_runs_and_survives_reload(tmp_path: Path) -> None:
    store = JsonlPersistence(tmp_path)
    events = [
        ("usage", {"session_id": "s1", "run_id": "r1", "model_id": "xai:grok-4.7", "session_cost": 1.0}),
        ("usage", {"session_id": "s1", "run_id": "r1", "model_id": "xai:grok-4.7", "session_cost": 2.45}),
        ("usage", {"session_id": "s1", "run_id": "child-r1", "parent_id": "child", "model_id": "openai:gpt-6-luna", "session_cost": 9}),
        ("usage", {"session_id": "s1", "run_id": "r2", "model_id": "openai:gpt-6-luna", "session_cost": 0.02}),
        ("run_completed", {"session_id": "s1", "session_cost": 99}),
    ]

    async def journal() -> dict[str, float]:
        for kind, payload in events:
            await store.append_event(event_type=kind, payload=payload)
        return store.session_costs("s1")

    assert asyncio.run(journal()) == {"xai:grok-4.7": 3.45, "openai:gpt-6-luna": 0.02}
    reloaded = JsonlPersistence(tmp_path)
    assert reloaded.session_costs("s1") == {"openai:gpt-6-luna": 0.02, "xai:grok-4.7": 3.45}
    assert not (tmp_path / "s1" / "cost-runs.json").exists()


def test_history_resume_honours_collected_mid_run_events() -> None:
    class Persistence:
        async def load_resume(self, *, session_id: str):
            messages = await self.load_conversation(session_id=session_id)
            return messages, messages

        async def load_conversation(self, *, session_id: str) -> list[Message]:
            return [
                Message(role="user", content="Inspect the files"),
                Message(
                    role="assistant",
                    content="Reading them.",
                    tool_calls=[
                        {
                            "id": "read-1",
                            "function": {
                                "name": "read_file",
                                "arguments": json.dumps({"path": "src/app.py"}),
                            },
                        }
                    ],
                ),
                Message(role="tool", content="ok", tool_call_id="read-1"),
                Message(role="assistant", content="Done."),
            ]

        async def load_events(self, *, session_id: str) -> list[tuple[str, dict[str, Any]]]:
            return [
                ("run_started", {"run_id": "run", "seq": 1}),
                (
                    "tool_execution_started",
                    {
                        "run_id": "run",
                        "seq": 2,
                        "tool_call_id": "read-1",
                        "collected": True,
                    },
                ),
                (
                    "tool_execution_completed",
                    {
                        "run_id": "run",
                        "seq": 3,
                        "tool_call_id": "read-1",
                        "collected": True,
                    },
                ),
                (
                    "run_completed",
                    {
                        "run_id": "run",
                        "seq": 4,
                        "output_text": "Done.",
                        "ts": 12.4,
                        "elapsed_seconds": 12.4,
                        "duration": "12s",
                        "completion_verb": "Percolated",
                    },
                ),
            ]

    class View:
        def __init__(self) -> None:
            self.mounted: list[Any] = []

        def add_notice(self, text: str, tone: str = "info") -> None:
            pass

        _tools: dict[str, Any] = {}
        is_running = True

        def reset_session_chrome(self, session: SessionChrome) -> None:
            pass

    agent = SimpleNamespace(
        artifacts=None,
        persistence=(store := Persistence()),
        session_store=store,
        session_costs=lambda _session_id: {},
        session_id="session",
        harness=SimpleNamespace(
            model_id="model",
            state=SimpleNamespace(context_limit=lambda _: 100),
        ),
    )
    view = View()
    view.mounted.extend(_built(asyncio.run(load_session_history(agent, view))))

    kinds = [type(widget).__name__ for widget in view.mounted]
    assert kinds == ["UserMessage", "CompletedRunSummary", "AssistantMessage"]
    summary = next(
        widget for widget in view.mounted if isinstance(widget, CompletedRunSummary)
    )
    assert summary.call_ids == ["read-1"]
    assert summary.render().plain == "Percolated for 12s"
    assistant = next(
        widget for widget in view.mounted if isinstance(widget, AssistantMessage)
    )
    assert assistant.message_text == "Done."


def test_history_resume_uses_persisted_protocol_arguments() -> None:
    class Persistence:
        async def load_resume(self, *, session_id: str):
            messages = await self.load_conversation(session_id=session_id)
            return messages, messages

        async def load_conversation(self, *, session_id: str) -> list[Message]:
            return [
                Message(role="user", content="Inspect the files"),
                Message(
                    role="assistant",
                    content="Reading them.",
                    tool_calls=[
                        {
                            "id": "read-1",
                            "function": {"name": "read_file", "arguments": "{}"},
                        },
                        {
                            "id": "patch-1",
                            "function": {"name": "patch", "arguments": "{}"},
                        },
                    ],
                ),
                Message(role="tool", content="ok", tool_call_id="read-1"),
                Message(
                    role="tool",
                    content="patched history.py (1 replacement(s), +4 bytes)",
                    tool_call_id="patch-1",
                ),
                Message(role="assistant", content="Done."),
            ]

        async def load_events(self, *, session_id: str) -> list[tuple[str, dict[str, Any]]]:
            return [
                ("run_started", {"run_id": "run", "seq": 1, "ts": 1.0}),
                (
                    "tool_execution_started",
                    {
                        "run_id": "run",
                        "seq": 2,
                        "tool_call_id": "read-1",
                        "tool_name": "read_file",
                        "arguments": {"path": "history.py"},
                        "collected": True,
                    },
                ),
                (
                    "tool_execution_started",
                    {
                        "run_id": "run",
                        "seq": 3,
                        "tool_call_id": "patch-1",
                        "tool_name": "patch",
                        "arguments": {"path": "labels.py", "old_str": "a", "new_str": "b"},
                        "collected": True,
                    },
                ),
                (
                    "run_completed",
                    {
                        "run_id": "run",
                        "seq": 4,
                        "output_text": "Done.",
                        "ts": 13.0,
                        "elapsed_seconds": 12.0,
                        "duration": "12s",
                        "completion_verb": "Percolated",
                    },
                ),
            ]

    class View:
        def __init__(self) -> None:
            self.mounted: list[Any] = []

        def add_notice(self, text: str, tone: str = "info") -> None:
            pass

        _tools: dict[str, Any] = {}
        is_running = True

        def reset_session_chrome(self, session: SessionChrome) -> None:
            pass

    agent = SimpleNamespace(
        artifacts=None,
        persistence=(store := Persistence()),
        session_store=store,
        session_costs=lambda _session_id: {},
        session_id="session",
        harness=SimpleNamespace(
            model_id="model",
            state=SimpleNamespace(context_limit=lambda _: 100),
        ),
    )
    view = View()
    view.mounted.extend(_built(asyncio.run(load_session_history(agent, view))))
    summary = next(widget for widget in view.mounted if isinstance(widget, CompletedRunSummary))
    summary.toggle()
    rendered = summary.render().plain
    assert rendered.startswith("Percolated for 12s")
    assert "Read history.py" in rendered
    assert "Update labels.py" in rendered
    assert rendered.split("\n")[1:] == ["├ Read history.py", "└ Update labels.py"]


def test_history_resume_restores_thoughts_as_compact_snapshots() -> None:
    class Persistence:
        async def load_resume(self, *, session_id: str):
            messages = await self.load_conversation(session_id=session_id)
            return messages, messages

        async def load_conversation(self, *, session_id: str) -> list[Message]:
            return [
                Message(role="user", content="Inspect the files"),
                Message(
                    role="assistant",
                    content="Reading them.",
                    tool_calls=[
                        {
                            "id": "read-1",
                            "function": {
                                "name": "read_file",
                                "arguments": json.dumps({"path": "src/app.py"}),
                            },
                        }
                    ],
                ),
                Message(role="tool", content="ok", tool_call_id="read-1"),
            ]

        async def load_events(self, *, session_id: str) -> list[tuple[str, dict[str, Any]]]:
            return [
                (
                    "reasoning_completed",
                    {"title": "Thought", "content": "I should inspect src/app.py first."},
                )
            ]

    class View:
        def __init__(self) -> None:
            self.mounted: list[Any] = []

        def add_notice(self, text: str, tone: str = "info") -> None:
            pass

        _tools: dict[str, Any] = {}
        is_running = True

        def reset_session_chrome(self, session: SessionChrome) -> None:
            pass

    agent = SimpleNamespace(
        artifacts=None,
        persistence=(store := Persistence()),
        session_store=store,
        session_costs=lambda _session_id: {},
        session_id="session",
        harness=SimpleNamespace(
            model_id="model",
            state=SimpleNamespace(context_limit=lambda _: 100),
        ),
    )
    view = View()
    view.mounted.extend(_built(asyncio.run(load_session_history(agent, view))))

    kinds = [type(widget).__name__ for widget in view.mounted]
    assert "ReasoningWidget" not in kinds
    summary = next(widget for widget in view.mounted if isinstance(widget, ToolCallSummary))
    assert any(isinstance(entry, ThoughtSnapshot) for entry in summary.entries)
    summary.toggle()
    rendered = summary.render().plain
    assert "Thought" in rendered
    assert "src/app.py" in rendered
    assert "Read app.py" in rendered


def test_text_then_tools_then_text_keeps_stream_order(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    app = CodingAgentApp(workspace=tmp_path)

    async def _run() -> None:
        async with app.run_test() as pilot:
            await pilot.pause()
            app.mount_transcript(UserMessage("inspect the bug"))
            app.set_thinking("Thinking…")
            app.set_assistant("I'll inspect the transcript next.", new=True)
            await pilot.pause()

            assert app._process is not None
            assert app._assistant is not None
            assert app._assistant.parent is app._process
            rendered = str(app._assistant.render())
            assert "SYMPHONY" not in rendered
            assert "◆" not in rendered

            app.finish_assistant()
            app.add_tool("call-1", "read_file")
            app.update_tool(
                "call-1",
                arguments={"path": "coding_agent/src/coding_agent/tui/transcript/surface.py"},
                status="done",
                result="ok",
            )
            app.set_assistant("The header was mounting twice.", new=True)
            app.finish_assistant()
            await pilot.pause()

            assert app._process is not None
            kinds = [
                type(item).__name__
                for item in app._process.timeline_items()
                if type(item).__name__ not in {"ThinkingStatus", "ProcessComplete"}
            ]
            assert kinds == [
                "AssistantMessage",
                "ToolCallSummary",
                "AssistantMessage",
            ]
            messages = [
                item
                for item in app._process.timeline_items()
                if isinstance(item, AssistantMessage)
            ]
            assert [message.message_text for message in messages] == [
                "I'll inspect the transcript next.",
                "The header was mounting twice.",
            ]

            app.finish_process("Completed")
            await pilot.pause()

            kinds = [
                type(item).__name__
                for item in app._process.timeline_items()
                if type(item).__name__ not in {"ThinkingStatus", "ProcessComplete"}
            ]
            assert kinds == ["CompletedRunSummary", "AssistantMessage"]
            messages = [
                item
                for item in app._process.timeline_items()
                if isinstance(item, AssistantMessage)
            ]
            assert [message.message_text for message in messages] == [
                "The header was mounting twice.",
            ]
            assert all("SYMPHONY" not in message.archive_text() for message in messages)
            assert all("◆" not in str(message.render()) for message in messages)
            archive = app._process.archive_text()
            assert "The header was mounting twice." in archive
            summary = app._process.query_one(ToolCallSummary)
            assert summary.call_ids == ["call-1"]

    asyncio.run(_run())


def test_streaming_assistant_updates_one_plain_text_widget(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    app = CodingAgentApp(workspace=tmp_path)

    async def _run() -> None:
        async with app.run_test() as pilot:
            await pilot.pause()
            app.set_assistant("First", new=True)
            app.set_assistant("First update")
            app.set_assistant("First update, then more")
            await pilot.pause()

            assistants = list(app.query(AssistantMessage))
            assert len(assistants) == 1
            assert assistants[0].message_text == "First update, then more"
            rendered = str(assistants[0].render())
            assert "SYMPHONY" not in rendered
            assert "◆" not in rendered
            assert assistants[0].archive_text() == "First update, then more"

    asyncio.run(_run())


def test_streamed_assistant_parses_each_settled_block_once(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    parsed: list[str] = []
    original = themed_markdown

    def spy(markup: str, **kwargs: object):
        parsed.append(str(markup))
        return original(markup, **kwargs)

    monkeypatch.setattr("coding_agent.tui.transcript.themed_markdown", spy)
    app = CodingAgentApp(workspace=tmp_path)

    async def _run() -> None:
        async with app.run_test() as pilot:
            await pilot.pause()
            app.set_assistant("# Hello\n\nwor", new=True)
            await pilot.pause()
            assert parsed.count("# Hello") == 1
            app.set_assistant("# Hello\n\nworld")
            await pilot.pause()
            assert parsed.count("# Hello") == 1
            app.finish_assistant()
            await pilot.pause()
            assert parsed[-1] == "world"
            settled = len(parsed)
            app.mount_transcript(UserMessage("next"))
            assert app._presenter is not None
            app._presenter.refresh_chrome()
            app.finish_assistant()
            await pilot.pause()
            assert len(parsed) == settled

    asyncio.run(_run())


def test_workspace_file_index_scans_once(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "turn.py").write_text("pass\n", encoding="utf-8")
    walks = {"n": 0}
    from coding_agent.tui.screens.files import _scan_workspace

    def counting_scan(*args: object, **kwargs: object):
        walks["n"] += 1
        return _scan_workspace(*args, **kwargs)

    monkeypatch.setattr("coding_agent.tui.screens.files._scan_workspace", counting_scan)
    index = WorkspaceFileIndex(tmp_path)
    first = file_matches(tmp_path, "turn", index=index)
    second = file_matches(tmp_path, "turn", index=index)
    assert [item.path for item in first] == ["src/turn.py"]
    assert second == first
    assert walks["n"] == 1
    index.invalidate()
    file_matches(tmp_path, "src", index=index)
    assert walks["n"] == 2


def test_resume_options_use_existing_persistence_api() -> None:
    class Persistence:
        async def load_resume(self, *, session_id: str):
            messages = await self.load_transcript(session_id=session_id)
            return messages, messages

        async def list_sessions(self) -> list[SessionSummary]:
            return [SessionSummary(session_id="saved-1", updated_at="2026-08-12T16:00:00+00:00")]

        async def load_transcript(self, *, session_id: str) -> list[Message]:
            assert session_id == "saved-1"
            return [
                Message(role="system", content="system"),
                Message(role="user", content=f"{COMPACTED_CONTEXT_MARK}\nold context"),
                Message(role="user", content="Fix the login flow"),
                Message(role="assistant", content="Done"),
            ]

    options = asyncio.run(load_session_options(Persistence()))

    assert options[0].first_message == "Fix the login flow"
    assert options[0].message_count == 4


def test_resume_options_skip_sessions_with_no_messages() -> None:

    class Persistence:
        async def list_sessions(self) -> list[SessionSummary]:
            return [
                SessionSummary(session_id="empty", updated_at="2026-08-12T17:00:00+00:00"),
                SessionSummary(session_id="saved", updated_at="2026-08-12T16:00:00+00:00"),
            ]

        async def load_transcript(self, *, session_id: str) -> list[Message]:
            return [] if session_id == "empty" else [Message(role="user", content="Fix the login flow")]

    options = asyncio.run(load_session_options(Persistence(), closed_only=False))

    assert [option.session_id for option in options] == ["saved"]


def test_resume_title_clipping_has_linear_measurement_cost(monkeypatch) -> None:
    from coding_agent.tui.screens import resume

    original = resume.cell_len
    measured = 0

    def counting(text: str) -> int:
        nonlocal measured
        measured += len(text)
        return original(text)

    monkeypatch.setattr(resume, "cell_len", counting)
    title = "x" * 50_000
    assert resume._fit(title, 80) == "x" * 79 + "…"
    assert measured <= len(title) + 80
    assert resume._fit("界界界", 5) == "界界…"
    assert resume._fit("abc", 0) == ""
    assert resume._fit("abc", 1) == "…"
    assert resume._fit("abc", 3) == "abc"


def test_resume_rows_keep_metadata_on_second_line() -> None:
    updated = (datetime.now(timezone.utc) - timedelta(days=66, hours=1)).isoformat()
    sessions = [
        SessionOption(f"session-{index:04d}", updated, "A" * 300, index)
        for index in range(1000)
    ]
    app = ResumeApp(sessions)

    async def _run() -> None:
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause()
            options = app.query_one("#resume-list", OptionList)
            assert options.option_count == 1000
            assert set(options._heights.values()) == {2}
            title = options.render_line(0).text
            meta = options.render_line(1).text
            next_title = options.render_line(2).text
            assert "A" * 40 in title
            assert "A" * 300 not in title
            assert "66d ago" in meta
            assert "session-0000" in meta
            assert "65d ago" not in title
            assert next_title.strip().startswith("›")

    asyncio.run(_run())


def test_resume_app_escape_exits_without_selection() -> None:
    app = ResumeApp([SessionOption("one", "2026-08-12T16:00:00+00:00", "Task", 1)])

    async def _run() -> None:
        async with app.run_test() as pilot:
            await pilot.press("escape")
            await pilot.pause()
            assert app.return_value is None

    asyncio.run(_run())


def test_textual_control_plane_posts_message() -> None:
    posted: list[ControlPlaneEvent] = []

    class FakeApp:
        def post_message(self, message: ControlPlaneEvent) -> None:
            posted.append(message)

    cp = TextualEventSink()
    cp.bind(FakeApp())

    async def _emit() -> None:
        await cp.emit("run_started", {"model_id": "openai:test"})

    asyncio.run(_emit())
    assert len(posted) == 1
    assert posted[0].event_type == "run_started"
    assert posted[0].payload["model_id"] == "openai:test"


def test_textual_control_plane_fork_isolates_approvals_and_shares_cancel() -> None:
    parent = TextualEventSink()
    child_allow = parent.fork()
    child_ask = parent.fork()
    assert child_allow.interaction._lock is parent.interaction._lock
    assert child_ask.interaction.pending is parent.interaction.pending
    parent.request_cancel("user_cancel")
    assert parent.cancelled
    assert child_allow.cancelled
    assert child_ask.cancelled
    assert child_allow.cancel_reason == "user_cancel"


def test_textual_control_plane_parent_answers_child_question() -> None:
    parent = TextualEventSink()
    child = parent.fork()

    async def _run() -> str:
        future = child.interaction.expect("child-q")
        parent.interaction.answer("child-q", "Allow once")
        return future.result()

    assert asyncio.run(_run()) == "Allow once"


def test_tui_run_agent_turn_delegates_to_agent(tmp_path: Path) -> None:
    class FakeAgent:
        user_addons = no_user_addons()
        learning_store = None
        async def shutdown(self) -> None:
            return None

        def __init__(self) -> None:
            self.calls: list[str] = []

        async def run(self, user_input: str, **kwargs: object) -> HarnessResult:
            self.calls.append(user_input)
            return HarnessResult(
                output_text=f"answer to {user_input}",
                messages=[
                    Message(role="system", content="system prompt"),
                    Message(role="user", content=user_input),
                    Message(role="assistant", content=f"answer to {user_input}"),
                ],
            )

    app = CodingAgentApp(workspace=tmp_path)
    fake_agent = FakeAgent()
    app._agent = fake_agent  # type: ignore[assignment]

    result = asyncio.run(app._run_agent_turn("first"))
    assert result.output_text == "answer to first"
    assert fake_agent.calls == ["first"]


def test_tui_maps_stream_usage_and_read_file_events(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    app = CodingAgentApp(workspace=tmp_path)

    async def _run() -> None:
        async with app.run_test() as pilot:
            await pilot.pause()
            assert app._presenter is not None
            app._thinking = None
            app._presenter.handle("run_started", {"model_id": "openai:test"})
            app._presenter.handle("turn_started", {"turn": 0, "message_count": 2})
            app._presenter.handle(
                "reasoning_delta",
                {
                    "turn": 0,
                    "summary_index": 0,
                    "delta": "Inspecting ",
                    "text": "Inspecting ",
                },
            )
            app._presenter.handle(
                "reasoning_delta",
                {
                    "turn": 0,
                    "summary_index": 0,
                    "delta": "the requested file.",
                    "text": "Inspecting the requested file.",
                },
            )
            app._presenter.handle(
                "reasoning_delta",
                {
                    "turn": 0,
                    "summary_index": 1,
                    "delta": "Choosing an implementation.",
                    "text": "Choosing an implementation.",
                },
            )
            app._presenter.handle("text_delta", {"turn": 0, "delta": "I’ll inspect it."})
            app._presenter.handle(
                "tool_call_started",
                {"tool_call_id": "read-1", "tool_name": "read_file"},
            )
            app._presenter.handle(
                "tool_call_delta",
                {"tool_call_id": "read-1", "delta": '{"path":"src/app.py"}'},
            )
            app._presenter.handle(
                "tool_execution_started",
                {
                    "tool_call_id": "read-1",
                    "tool_name": "read_file",
                    "arguments": {"path": "src/app.py"},
                },
            )
            app._presenter.handle(
                "tool_execution_completed",
                {
                    "tool_call_id": "read-1",
                    "tool_name": "read_file",
                    "result": "line one\nline two\n",
                },
            )
            app._presenter.handle(
                "tool_execution_started",
                {
                    "tool_call_id": "bash-1",
                    "tool_name": "bash",
                    "arguments": {"command": "pytest -q"},
                },
            )
            app._presenter.handle(
                "tool_execution_completed",
                {
                    "tool_call_id": "bash-1",
                    "tool_name": "bash",
                    "result": "clean",
                },
            )
            app._presenter.handle(
                "usage",
                {
                    "turn": 0,
                    "prompt_tokens": 120,
                    "completion_tokens": 30,
                    "reasoning_tokens": 18,
                    "total_tokens": 150,
                    "cumulative_tokens": 150,
                    "estimated": False,
                },
            )
            await pilot.pause()

            app._presenter.flush_stream_paints()
            thinking = app.query_one(ThinkingStatus)
            group = app.query_one(ToolCallSummary)
            assert group.call_ids == ["read-1"]
            assert "120 in / 30 out" in str(thinking.render())
            assert "18 reasoning" in str(thinking.render())
            assert app._assistant is not None
            assert "inspect it" in app._assistant.message_text.lower()
            thoughts = list(app.query(ReasoningWidget))
            assert len(thoughts) == 1
            assert not thoughts[0].collapsed
            assert "Inspecting the requested file" in thoughts[0].reasoning_text
            assert "Choosing an implementation" in thoughts[0].reasoning_text
            thought_body = _thought_text(thoughts[0].query_one(".reasoning-text"))
            assert "Inspecting the requested file" in thought_body
            assert "Choosing an implementation" in thought_body

            app._presenter.handle(
                "run_completed",
                {
                    "usage": {
                        "prompt_tokens": 120,
                        "completion_tokens": 30,
                        "reasoning_tokens": 18,
                        "total_tokens": 150,
                    }
                },
            )
            await pilot.pause()
            assert not list(app.query(ReasoningWidget))
            summary = app.query_one(CompletedRunSummary)
            assert summary.call_ids == ["read-1", "bash-1"]
            assert not list(app.query(BashToolWidget))
            process = app.query_one(RunProcess)
            completions = list(process.query(".process-complete"))
            assert len(completions) == 1
            rendered_complete = str(completions[0].render())
            assert "(↑120 ↓30)" in rendered_complete
            assert "1 model call" in rendered_complete
            assert "2 tool calls" in rendered_complete
            assert list(process.query(CompletedRunSummary)) == [summary]
            assert not summary.is_expanded
            await pilot.click(summary)
            await pilot.pause()
            assert summary.is_expanded
            assert "Read app.py" in summary.render().plain
            thought = summary.entries[0]
            assert "Inspecting the requested file" in thought.content
            assert "Choosing an implementation" in thought.content

    asyncio.run(_run())


def test_tui_animates_working_gradient_while_rate_limit_retries(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    app = CodingAgentApp(workspace=tmp_path)

    async def _run() -> None:
        async with app.run_test() as pilot:
            await pilot.pause()
            assert app._presenter is not None
            app._presenter.handle("run_started", {"model_id": "openai:test"})
            app._presenter.handle("turn_started", {"turn": 0, "message_count": 2})
            app._presenter.handle(
                "model_retry_scheduled",
                {"turn": 0, "retry_after": 2.5, "attempt": 1},
            )
            await pilot.pause()

            thinking = app.query_one(ThinkingStatus)
            first = thinking.render()
            first_styles = [span.style for span in first.spans]
            thinking._advance_gradient()
            second = thinking.render()
            second_styles = [span.style for span in second.spans]

            assert "Working" in first.plain
            assert "retrying in 2.5s" in first.plain
            assert "attempt 1" in first.plain
            assert first_styles != second_styles
            assert app._ui_state.detail == "rate limited; retrying in 2.5s"

    asyncio.run(_run())


def test_tui_labels_stream_error_retry(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    app = CodingAgentApp(workspace=tmp_path)

    async def _run() -> None:
        async with app.run_test() as pilot:
            await pilot.pause()
            assert app._presenter is not None
            app._presenter.handle("run_started", {"model_id": "openai:test"})
            app._presenter.handle("turn_started", {"turn": 0, "message_count": 2})
            app._presenter.handle(
                "model_retry_scheduled",
                {
                    "turn": 0,
                    "retry_after": 1,
                    "attempt": 1,
                    "reason": "stream_error",
                    "resets_stream": True,
                },
            )
            await pilot.pause()

            thinking = app.query_one(ThinkingStatus).render()
            assert "Stream error" in thinking.plain
            assert "retrying in 1s" in thinking.plain
            assert app._ui_state.detail == "stream error; retrying in 1s"

    asyncio.run(_run())


def test_tui_labels_ssl_mac_retry(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    app = CodingAgentApp(workspace=tmp_path)

    async def _run() -> None:
        async with app.run_test() as pilot:
            await pilot.pause()
            assert app._presenter is not None
            app._presenter.handle("run_started", {"model_id": "openai:test"})
            app._presenter.handle("turn_started", {"turn": 0, "message_count": 2})
            app._presenter.handle(
                "model_retry_scheduled",
                {
                    "turn": 0,
                    "retry_after": 1,
                    "attempt": 2,
                    "reason": "ssl_mac_error",
                    "resets_stream": True,
                },
            )
            await pilot.pause()

            thinking = app.query_one(ThinkingStatus).render()
            assert "SSL MAC error" in thinking.plain
            assert "retrying in 1s" in thinking.plain
            assert "attempt 2" in thinking.plain
            assert app._ui_state.detail == "SSL MAC error; retrying in 1s"

    asyncio.run(_run())


def test_bash_card_uses_timeline_header_and_stays_after_the_stretch(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    app = CodingAgentApp(workspace=tmp_path)

    async def _run() -> None:
        async with app.run_test() as pilot:
            await pilot.pause()
            app.add_tool("bash-1", "bash")
            app.update_tool(
                "bash-1",
                arguments={"command": "git diff --check && git diff --stat"},
                status="running",
            )
            await pilot.pause()

            bash = app.query_one(BashToolWidget)
            assert "Bash git diff --check" in str(bash.query_one(".bash-tool-label").render())
            assert bash.status == "running"
            assert not list(bash.query("CollapsibleTitle"))
            assert not list(app.query(ToolCallSummary))

            header = bash.query_one(".bash-tool-header")
            prompt = app.query_one("#prompt", PromptInput)
            await pilot.click(header)
            await pilot.pause()
            assert bash.collapsed
            assert not isinstance(app.screen, ToolCallModal)
            assert prompt.has_focus

            app.update_tool("bash-1", status="done", result="clean")
            app.set_assistant("Command finished.", new=True)
            await pilot.pause()
            assert app.query_one(BashToolWidget) is bash
            assert bash.status == "done"
            assert not list(app.query(ToolCallSummary))
            await pilot.click(header)
            await pilot.pause()
            assert not bash.collapsed
            assert not isinstance(app.screen, ToolCallModal)
            await pilot.click(header)
            await pilot.pause()
            assert bash.collapsed
            await pilot.click(header, times=2)
            await pilot.pause()
            assert isinstance(app.screen, ToolCallModal)
            assert bash.collapsed
            assert "clean" in _static_text(app.screen.query_one("#tool-detail", Static))
            await pilot.press("escape")
            await pilot.pause()
            assert not isinstance(app.screen, ToolCallModal)

    asyncio.run(_run())


def test_tool_header_text_keeps_truncated_markup_literal() -> None:
    command = "echo [link=" + "a" * 200
    target = header_target(clip_text(command, 180))
    content = tool_header_text("Bash", target, "preparing")
    assert content.plain.startswith("Bash echo [link=")
    assert "[/]" not in content.plain
    assert "\n" not in header_target("uv run python - <<'PY'\nprint('[/]')\nPY")


def test_bash_header_renders_command_markup_literally(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    app = CodingAgentApp(workspace=tmp_path)
    command = (
        "uv run python - <<'PY'\n"
        "from coding_agent.tui.tools import BashToolWidget\n"
        "print('[link=' + 'x' * 200)\n"
        "print('[/]')\n"
        "PY"
    )

    async def _run() -> None:
        async with app.run_test() as pilot:
            await pilot.pause()
            app.add_tool("bash-1", "bash")
            app.update_tool("bash-1", arguments={"command": command}, status="preparing")
            await pilot.pause()
            label = str(app.query_one(".bash-tool-label").render())
            assert label.startswith("Bash uv run python - <<'PY' from coding_agent.tui.tools import")
            assert "[link=" in label

    asyncio.run(_run())


def test_tool_timeline_columns_align_across_rows_and_cards(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    app = CodingAgentApp(workspace=tmp_path)

    async def _run() -> None:
        async with app.run_test() as pilot:
            await pilot.pause()
            app.add_tool("search-1", "search")
            app.update_tool(
                "search-1", arguments={"query": "collapsible"}, status="running"
            )
            app.add_tool("read-1", "read_file")
            app.update_tool(
                "read-1", arguments={"path": "src/app.py"}, status="running"
            )
            app.add_tool("patch-1", "patch")
            app.update_tool(
                "patch-1",
                arguments={
                    "path": "src/app.py",
                    "old_str": "old\n",
                    "new_str": "new\n",
                },
                status="running",
            )
            app.add_tool("bash-1", "bash")
            app.update_tool(
                "bash-1", arguments={"command": "pytest -q"}, status="running"
            )
            await pilot.pause()

            group = app.query_one(ToolCallSummary)
            assert group.call_ids == ["search-1", "read-1"]
            assert not group.is_expanded
            group.toggle()
            assert group.render().plain.splitlines()[1:] == [
                "├ Search collapsible",
                "└ Read app.py",
            ]
            patch = app.query_one(PatchDiffWidget)
            bash = app.query_one(BashToolWidget)
            patch_label = patch.query_one(".tool-call-label")
            bash_label = bash.query_one(".bash-tool-label")
            assert patch_label.region.x == bash_label.region.x == group.content_region.x
            assert str(patch_label.render()).startswith("Update app.py +1 -1")
            assert str(bash_label.render()).startswith("Bash pytest -q")

    asyncio.run(_run())


def test_patch_card_updates_in_place_until_manually_expanded(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    app = CodingAgentApp(workspace=tmp_path)

    async def _run() -> None:
        async with app.run_test() as pilot:
            await pilot.pause()
            app.add_tool("patch-1", "patch")
            await pilot.pause()
            widget = app.query_one(PatchDiffWidget)
            heights = [widget.region.height]
            assert widget.collapsed

            arguments = {
                "path": "src/app.py",
                "old_str": "old\n",
                "new_str": "new\n",
            }
            app.update_tool("patch-1", arguments=arguments)
            await pilot.pause()
            heights.append(widget.region.height)

            app.update_tool("patch-1", arguments=arguments, status="running")
            await pilot.pause()
            heights.append(widget.region.height)

            app.update_tool("patch-1", status="done", result="patched src/app.py")
            app.set_assistant("Patched the file.", new=True)
            await pilot.pause()
            heights.append(widget.region.height)
            assert len(set(heights)) == 1
            assert widget.collapsed
            assert app.query_one(PatchDiffWidget) is widget
            assert app._tools["patch-1"] is widget
            assert not list(app.query(ToolCallSummary))

    asyncio.run(_run())


def test_tool_and_thought_blocks_get_one_row_margin(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    app = CodingAgentApp(workspace=tmp_path)
    block = (1, 0, 1, 0)

    async def _run() -> None:
        async with app.run_test() as pilot:
            await pilot.pause()
            app.set_reasoning("Checking the loader.")
            await pilot.pause()
            thought = app.query_one(ReasoningWidget)
            assert tuple(thought.styles.margin) == block

            app.finish_reasoning()
            app.add_tool("read-1", "read_file")
            app.update_tool("read-1", arguments={"path": "src/app.py"}, status="running")
            app.add_tool("bash-1", "bash")
            app.update_tool("bash-1", arguments={"command": "pytest -q"}, status="running")
            await pilot.pause()

            assert thought.has_class("is-complete")
            assert tuple(thought.styles.margin) == block
            group = app.query_one(ToolCallSummary)
            bash = app.query_one(BashToolWidget)
            assert group.call_ids == ["read-1"]
            assert tuple(group.styles.margin) == block
            assert tuple(bash.styles.margin) == block
            assert group.region.y - thought.region.bottom == 1
            assert bash.region.y - group.region.bottom == 1

    asyncio.run(_run())


def test_mouse_wheel_releases_transcript_anchor(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    app = CodingAgentApp(workspace=tmp_path)

    async def _run() -> None:
        async with app.run_test(size=(80, 24)) as pilot:
            await pilot.pause()
            app.mount_transcript(Static("\n".join(f"line {i}" for i in range(80))))
            await pilot.pause()
            transcript = app.query_one("#transcript", TranscriptScroll)
            transcript.scroll_end(animate=False, force=True)
            await pilot.pause()
            assert transcript.is_anchored
            assert transcript.scroll_y > 0
            parked = transcript.scroll_y

            transcript.post_message(
                events.MouseScrollUp(transcript, 1, 1, 0, -1, 0, False, False, False)
            )
            await pilot.pause()
            assert transcript.scroll_y < parked
            assert not transcript.is_anchored or transcript._anchor_released

            app.query_one("#composer").refresh(layout=True)
            await pilot.pause()
            assert transcript.scroll_y < parked

            transcript.scroll_home(animate=False, force=True)
            await pilot.pause()
            transcript.anchor()
            transcript.post_message(
                events.MouseScrollUp(transcript, 1, 1, 0, -1, 0, False, False, False)
            )
            await pilot.pause()
            left = transcript.scroll_y
            assert left < transcript.max_scroll_y
            transcript.anchor()
            await pilot.pause()
            assert transcript.scroll_y == left

    asyncio.run(_run())


def test_live_tool_updates_do_not_hijack_transcript_scroll(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    app = CodingAgentApp(workspace=tmp_path)

    async def _run() -> None:
        async with app.run_test() as pilot:
            await pilot.pause()
            app.mount_transcript(Static("\n".join(f"line {i}" for i in range(80))))
            await pilot.pause()
            transcript = app.query_one("#transcript", VerticalScroll)
            transcript.scroll_end(animate=False, force=True)
            await pilot.pause()
            assert transcript.scroll_y > 0

            transcript.scroll_home(animate=False, force=True)
            await pilot.pause()
            assert transcript.scroll_y == 0

            app.add_tool("bash-1", "bash")
            app.update_tool(
                "bash-1", arguments={"command": "pytest -q"}, status="running"
            )
            app.update_tool("bash-1", status="done", result="clean")
            await pilot.pause()
            assert transcript.scroll_y == 0

    asyncio.run(_run())


@pytest.mark.parametrize("content", ["Literal [/] tag", "[bold]literal[/bold] [/missing]"])
def test_reasoning_and_queued_prompt_render_markup_literally(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, content: str
) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    app = CodingAgentApp(workspace=tmp_path)

    async def _run() -> None:
        async with app.run_test() as pilot:
            await pilot.pause()
            assert app._presenter is not None
            app._presenter.handle("run_started", {"model_id": "openai:gpt-5.6-luna"})
            app._presenter.handle(
                "reasoning_delta",
                {"turn": 0, "summary_index": 0, "delta": content, "text": content},
            )
            app._presenter.flush_stream_paints()
            app.query_one("#queued-prompt-row", QueuedPrompt).refresh_queue([InboxItem(
                session_id="s1", kind="user", origin="user", content=content, delivery="queue")], busy=True)
            await pilot.pause()

            thought = app.query_one(ReasoningWidget)
            assert _thought_text(thought.query_one(".reasoning-text")) == content
            assert str(app.query_one("#queued-prompt-text", Static).render()) == f"Queued: {content}"

            updated = content + " another [/]"
            thought.set_content(updated)
            await pilot.pause()
            assert _thought_text(thought.query_one(".reasoning-text")) == updated
            thought.complete()
            await pilot.pause()
            assert _thought_text(thought.query_one(".reasoning-text")) == updated

    asyncio.run(_run())


def test_reasoning_delta_paints_visible_thought_body(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    app = CodingAgentApp(workspace=tmp_path)

    async def _run() -> None:
        async with app.run_test() as pilot:
            await pilot.pause()
            assert app._presenter is not None
            app._presenter.handle("run_started", {"model_id": "openai:gpt-5.6-luna"})
            app._presenter.handle("turn_started", {"turn": 0, "message_count": 2})
            app._presenter.handle(
                "reasoning_delta",
                {
                    "turn": 0,
                    "summary_index": 0,
                    "delta": (
                        "**Explaining application context**\n\n"
                        "The file uses a lock during writes."
                    ),
                    "text": (
                        "**Explaining application context**\n\n"
                        "The file uses a lock during writes."
                    ),
                },
            )
            app._presenter.flush_stream_paints()
            await pilot.pause()

            thought = app.query_one(ReasoningWidget)
            header = thought.query_one(ReasoningHeader)
            label = thought.query_one(".reasoning-label")
            body = thought.query_one(".reasoning-text")
            rendered = _thought_text(body)
            assert header.query_one(".reasoning-label") is label
            assert "Thinking…" in str(label.render())
            assert str(thought.query_one(".reasoning-status").render()).strip() == ""
            assert "Explaining application context" in rendered
            assert "The file uses a lock during writes." in rendered
            assert not thought.collapsed

            app._presenter.handle(
                "reasoning_delta",
                {
                    "turn": 0,
                    "summary_index": 0,
                    "delta": " Later tools will read it.",
                    "text": (
                        "**Explaining application context**\n\n"
                        "The file uses a lock during writes. Later tools will read it."
                    ),
                },
            )
            app._presenter.flush_stream_paints()
            await pilot.pause()
            rendered = _thought_text(thought.query_one(".reasoning-text"))
            assert "Later tools will read it." in rendered

            app._presenter.handle("text_delta", {"turn": 0, "delta": "I'll inspect it."})
            app._presenter.flush_stream_paints()
            await pilot.pause()

            thought = app.query_one(ReasoningWidget)
            completed_body = _thought_text(thought.query_one(".reasoning-text"))
            assert thought.title.startswith("Thought ")
            assert thought.title.endswith("s")
            assert not thought.collapsed
            assert "The file uses a lock during writes." in completed_body
            assert "Later tools will read it." in completed_body

    asyncio.run(_run())


@pytest.mark.parametrize(
    ("content", "expected_title"),
    [
        ("# Inspecting files\n\nReading the repository.", "Thought 0.0s"),
        ("__Planning changes__\n\nReviewing the code.", "Thought 0.0s"),
        ("Explaining application context\n\nThis is ordinary prose.", "Thought 0.0s"),
        ("**Bold opening sentence.** More prose follows.", "Thought 0.0s"),
    ],
)
def test_reasoning_title_uses_only_a_standalone_markdown_heading(
    content: str, expected_title: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("coding_agent.tui.process.monotonic", lambda: 0.0)
    thought = ReasoningWidget(content)
    thought.complete()
    assert thought.title == expected_title


def test_whole_thought_is_timed_from_turn_start_to_its_last_text(monkeypatch: pytest.MonkeyPatch) -> None:
    from coding_agent.tui.transcript.surface import TranscriptSurface

    now = [100.0]
    monkeypatch.setattr("coding_agent.tui.process.monotonic", lambda: now[0])

    class Surface(TranscriptSurface):
        _reasoning = _thinking = None

        def __init__(self) -> None:
            self.mounted: list[ReasoningWidget] = []

        def _mount_process_item(self, widget) -> None:  # type: ignore[no-untyped-def]
            self.mounted.append(widget)

    surface = Surface()
    surface._thought_since = 100.0
    now[0] = 104.0
    surface.set_reasoning("**Exploring**\n\nfirst", new=True)
    now[0] = 104.1
    surface.finish_reasoning()
    now[0] = 106.5
    surface.set_reasoning("**Inspecting**\n\nsecond", new=True)
    now[0] = 106.6
    surface.finish_reasoning()
    assert [thought.title for thought in surface.mounted] == ["Thought 4.0s", "Thought 2.5s"]


def test_slash_command_discovery_and_model_resolution() -> None:
    assert [command.name for command in command_matches("/mo")] == ["model"]
    assert "personality" in [command.name for command in SLASH_COMMANDS]
    assert "diff" in [command.name for command in SLASH_COMMANDS]
    assert "learning" in [command.name for command in SLASH_COMMANDS]
    assert not {"plan", "plans", "mode"} & {command.name for command in SLASH_COMMANDS}
    assert "effort" in [command.name for command in SLASH_COMMANDS]
    assert "context" in [command.name for command in SLASH_COMMANDS]
    assert "dashboard" in [command.name for command in SLASH_COMMANDS]
    assert not {"addon", "clear", "installed", "perf", "session"} & {command.name for command in SLASH_COMMANDS}
    assert [command.name for command in command_matches("/add")] == ["addons"]
    assert [command.name for command in command_matches("/dash")] == ["dashboard"]
    assert [command.name for command in command_matches("/lea")] == ["learning"]
    assert [model.id for model in model_matches("5.6-luna")] == [
        "openai:gpt-5.6-luna"
    ]
    assert find_personality("warm").id == "warm"  # type: ignore[union-attr]
    assert [item.id for item in personality_matches("prec")] == ["precise"]
    assert [effort.id for effort in effort_matches("xh")] == ["xhigh"]
    assert [effort.id for effort in EFFORT_CATALOG] == [
        "default",
        "none",
        "minimal",
        "low",
        "medium",
        "high",
        "xhigh",
        "max",
    ]


def test_effort_is_only_available_when_model_advertises_effort() -> None:
    assert model_supports_effort("openai:gpt-5.6-luna")
    assert effort_options_for_model("openai:gpt-5.6-luna")
    assert not model_supports_effort("gemini:gemma-4-31b-it")
    assert effort_options_for_model("gemini:gemma-4-31b-it") == ()
    assert command_matches("/e", include_effort=False) == ()


def test_file_mentions_are_ranked_and_preserve_prompt_text(tmp_path: Path) -> None:
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "turn.py").write_text("pass\n", encoding="utf-8")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_turn.py").write_text("pass\n", encoding="utf-8")
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "config").write_text("hidden", encoding="utf-8")

    matches = file_matches(tmp_path, "turn")

    assert [match.path for match in matches] == ["src/turn.py", "tests/test_turn.py"]
    assert active_file_mention("Review @tur") == (7, "tur")
    assert active_file_mention("Review @src/turn.py next") is None
    assert complete_file_mention("Review @tur", "src/turn.py") == (
        "Review @src/turn.py ",
        20,
    )


def test_at_file_selector_uses_existing_composer_menu(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "turn.py").write_text("pass\n", encoding="utf-8")
    app = CodingAgentApp(workspace=tmp_path)

    async def _run() -> None:
        async with app.run_test() as pilot:
            await pilot.pause()
            prompt = app.query_one("#prompt")
            prompt.value = "Review @tur"
            await pilot.pause()
            await app.workers.wait_for_complete()
            await pilot.pause()

            menu = app.query_one("#slash-menu", SlashMenu)
            assert menu.display
            assert menu.is_file_selector
            assert menu.selected_value == "@src/turn.py"

            await pilot.press("tab")
            await pilot.pause()
            assert prompt.value == "Review @src/turn.py "
            assert prompt.cursor_position == len(prompt.value)
            assert not menu.display

            prompt.value = "Also inspect @tur"
            await pilot.pause()
            await pilot.press("enter")
            await pilot.pause()
            assert prompt.value == "Also inspect @src/turn.py "
            assert not menu.display

    asyncio.run(_run())


@pytest.mark.slow
def test_file_selector_scrolls_to_keep_selection_visible(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    for index in range(20):
        (tmp_path / f"file_{index:02}.py").write_text("pass\n", encoding="utf-8")
    app = CodingAgentApp(workspace=tmp_path)

    async def _run() -> None:
        async with app.run_test() as pilot:
            await pilot.pause()
            prompt = app.query_one("#prompt")
            prompt.value = "Review @file_"
            await pilot.pause()
            await app.workers.wait_for_complete()
            await pilot.pause()

            menu = app.query_one("#slash-menu", SlashMenu)
            assert menu.display
            assert len(menu._files) == 20
            assert menu.scroll_y == 0

            for _ in range(12):
                await pilot.press("down")
            await pilot.pause()

            assert menu.selected_index == 12
            assert menu.scroll_y > 0
            assert menu.selected_value == "@file_12.py"
            assert menu.styles.scrollbar_size_vertical == 1

            menu.post_message(
                events.MouseScrollDown(menu, 0, 0, 0, 1, 0, False, False, False)
            )
            await pilot.pause()
            assert menu.selected_index == 13

            menu.post_message(
                events.MouseScrollUp(menu, 0, 0, 0, -1, 0, False, False, False)
            )
            await pilot.pause()
            assert menu.selected_index == 12

    asyncio.run(_run())


def test_ask_user_structured_questions_through_tui(tmp_path: Path) -> None:
    import json

    from coding_agent.tools.ask_user import AskUserTool

    app = CodingAgentApp(workspace=tmp_path)

    async def _run() -> None:
        async with app.run_test() as pilot:
            task = asyncio.create_task(AskUserTool(str(tmp_path)).execute(sink=app.sink, args={
                "questions": [
                    {"id": "features", "header": "Features", "question": "Which features?",
                     "options": [{"label": "A", "description": "First"}, {"label": "B", "description": "Second"}],
                     "multi_select": True},
                    {"id": "name", "question": "Which name?", "options": [{"label": "Default"}]},
                ],
            }))
            for _ in range(30):
                await pilot.pause()
                if app._pending_question_id:
                    break
            menu = app.query_one("#slash-menu", SlashMenu)
            assert "First" in str(menu.options[menu._option_offset].prompt)
            await pilot.press("space", "down", "space", "enter")
            for _ in range(30):
                await pilot.pause()
                if menu._question_text.endswith("Which name?"):
                    break
            await pilot.press("c", "u", "s", "t", "o", "m", "enter")
            for _ in range(30):
                await pilot.pause()
                if menu._question_text == "Review your answers":
                    break
            assert menu._question_text == "Review your answers"
            rows = [str(option.prompt) for option in menu.options]
            assert any("A, B" in row for row in rows)
            assert any("custom" in row for row in rows)
            await pilot.press("enter")
            await pilot.pause()
            assert json.loads(await asyncio.wait_for(task, 2)) == {"answers": {"features": ["A", "B"], "name": "custom"}}

    asyncio.run(_run())


def test_ask_user_multi_step_form_recommends_navigates_and_submits(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    app = CodingAgentApp(workspace=tmp_path)
    questions = [
        {
            "id": "db",
            "header": "Database",
            "question": "Which database?",
            "options": [
                {"label": "SQLite", "description": "Local file."},
                {"label": "Postgres", "description": "Server.", "recommended": True},
                {"label": "MySQL", "description": "Another server."},
            ],
        },
        {
            "id": "features",
            "header": "Features",
            "question": "Which features?",
            "multi_select": True,
            "options": [
                {"label": "History", "description": "Earlier chats."},
                {"label": "Search", "description": "Find text."},
            ],
        },
    ]
    payload = {
        "request_id": "form-1",
        "question": questions[0]["question"],
        "choices": [option["label"] for option in questions[0]["options"]],
        "kind": "question",
        "question_header": "Database",
        "question_index": 1,
        "question_count": 2,
        "multi_select": False,
        "question_options": questions[0]["options"],
        "questions": questions,
    }

    async def _run() -> None:
        async with app.run_test(size=(100, 32)) as pilot:
            await pilot.pause()
            answer = app.sink.interaction.expect("form-1")
            app._show_question(payload)
            await pilot.pause()
            menu = app.query_one("#slash-menu", SlashMenu)
            assert menu.border_title == "Database · 1 of 2"
            tabs = str(menu.options[0].prompt)
            assert "←" in tabs and "▸ Database" in tabs and "○ Features" in tabs and "○ Submit" in tabs
            first = str(menu.options[menu._option_offset].prompt)
            second = str(menu.options[menu._option_offset + 1].prompt)
            assert "SQLite" in first and "(Recommended)" not in first
            assert "Postgres (Recommended)" in second
            assert menu.selected_index == 1
            hint = str(menu.options[-1].prompt)
            assert "Tab/←→ switch" in hint and "Enter next" in hint

            await pilot.press("down", "enter")
            await pilot.pause()
            assert menu.border_title == "Features · 2 of 2"
            tabs = str(menu.options[0].prompt)
            assert "✓ Database" in tabs and "▸ Features" in tabs and "○ Submit" in tabs
            hint = str(menu.options[-1].prompt)
            assert "Space toggle" in hint and "Enter review" in hint

            await pilot.press("tab")
            await pilot.pause()
            assert menu.border_title == "Submit"
            review = [str(option.prompt) for option in menu.options]
            assert any("MySQL" in row for row in review)
            assert any("not answered" in row for row in review)
            assert any("Enter next unanswered" in row for row in review)
            await pilot.press("enter")
            await pilot.pause()
            assert menu.border_title == "Features · 2 of 2"

            await pilot.press("space", "down", "space")
            await pilot.pause()
            assert "[x] History" in str(menu.options[menu._option_offset].prompt)
            assert "[x] Search" in str(menu.options[menu._option_offset + 1].prompt)
            await pilot.press("enter")
            await pilot.pause()
            assert menu.border_title == "Submit"
            review = [str(option.prompt) for option in menu.options]
            assert any("MySQL" in row for row in review)
            assert any("History, Search" in row for row in review)
            assert any("Enter submit" in row for row in review)

            await pilot.press("left")
            await pilot.pause()
            assert menu.border_title == "Features · 2 of 2"
            assert "[x] History" in str(menu.options[menu._option_offset].prompt)
            assert "[x] Search" in str(menu.options[menu._option_offset + 1].prompt)
            await pilot.press("left")
            await pilot.pause()
            assert menu.border_title == "Database · 1 of 2"
            assert menu.selected_index == 2

            await pilot.press("shift+tab")
            await pilot.pause()
            assert menu.border_title == "Submit"
            await pilot.press("enter")
            await pilot.pause()
            assert json.loads(answer.result()) == {"answers": {"db": "MySQL", "features": ["History", "Search"]}}

    asyncio.run(_run())


def test_ask_user_single_question_recommends_an_option(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    app = CodingAgentApp(workspace=tmp_path)

    async def _run() -> None:
        async with app.run_test(size=(100, 32)) as pilot:
            await pilot.pause()
            answer = app.sink.interaction.expect("q-rec")
            app._show_question(
                {
                    "request_id": "q-rec",
                    "question": "Which database?",
                    "choices": ["SQLite", "Postgres"],
                    "kind": "question",
                    "question_header": "Database",
                    "question_options": [
                        {"label": "SQLite", "description": "Local file."},
                        {"label": "Postgres", "description": "Server.", "recommended": True},
                    ],
                }
            )
            await pilot.pause()
            menu = app.query_one("#slash-menu", SlashMenu)
            assert menu.selected_index == 1
            assert "Postgres (Recommended)" in str(menu.options[menu._option_offset + 1].prompt)
            assert "Tab/←→ switch" not in str(menu.options[-1].prompt)
            await pilot.press("enter")
            await pilot.pause()
            assert answer.result() == "Postgres"

    asyncio.run(_run())


def test_ask_user_form_fits_the_narrow_card(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    app = CodingAgentApp(workspace=tmp_path)
    questions = [
        {"id": "db", "header": "Database", "question": "Which database?",
         "options": [{"label": "SQLite"}, {"label": "Postgres"}]},
        {"id": "features", "header": "Features", "question": "Which features?", "multi_select": True,
         "options": [{"label": "History"}, {"label": "Search"}]},
    ]

    async def _run() -> None:
        async with app.run_test(size=(58, 34)) as pilot:
            await pilot.pause()
            app.sink.interaction.expect("form-narrow")
            app._show_question({
                "request_id": "form-narrow",
                "question": questions[0]["question"],
                "choices": ["SQLite", "Postgres"],
                "kind": "question",
                "question_header": "Database",
                "question_index": 1,
                "question_count": 2,
                "question_options": questions[0]["options"],
                "questions": questions,
            })
            await pilot.pause()
            menu = app.query_one("#slash-menu", SlashMenu)
            assert menu.border_title == "Database · 1 of 2"
            assert str(menu.options[0].prompt) == " Which database?"
            await pilot.press("enter")
            await pilot.pause()
            assert menu.border_title == "Features · 2 of 2"
            hint = str(menu.options[-1].prompt)
            assert "space toggle" in hint and "enter next" in hint

    asyncio.run(_run())


def test_ask_user_card_matches_the_approval_card_design(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    app = CodingAgentApp(workspace=tmp_path)

    async def _run() -> None:
        async with app.run_test(size=(100, 32)) as pilot:
            await pilot.pause()
            answer = app.sink.interaction.expect("q-1")
            app._show_question(
                {
                    "request_id": "q-1",
                    "question": "Which features should the first cut include?",
                    "choices": ["History", "Search"],
                    "kind": "question",
                    "question_header": "Features",
                    "question_index": 2,
                    "question_count": 3,
                    "multi_select": True,
                    "question_options": [
                        {"label": "History", "description": "Reopen earlier conversations."},
                        {
                            "label": "Search",
                            "description": "Find a past message by text.",
                            "preview": "search box in the top bar",
                        },
                    ],
                }
            )
            await pilot.pause()

            menu = app.query_one("#slash-menu", SlashMenu)
            assert menu.has_class("question-menu")
            assert not menu.has_class("permission-menu")
            assert menu.border_title == "Features · 2 of 3"
            assert app.query_one("#approval-menu", SlashMenu).display is False
            assert str(menu.options[0].prompt) == " Which features should the first cut include?"
            assert str(menu.options[1].prompt) == ""
            first, second = (
                str(menu.options[index].prompt) for index in (menu._option_offset, menu._option_offset + 1)
            )
            assert "[ ] History" in first and "Reopen earlier conversations." in first
            assert "[ ] Search" in second and "Find a past message by text." in second
            assert "\n" in second and "search box in the top bar" in second
            assert menu.region.bottom <= app.query_one("#composer").region.y
            assert "Space toggle" in str(menu.options[-1].prompt)

            await pilot.press("space")
            await pilot.pause()
            assert "[x] History" in str(menu.options[menu._option_offset].prompt)
            await pilot.press("enter")
            await pilot.pause()
            assert json.loads(answer.result()) == ["History"]
            assert not menu.has_class("question-menu")
            assert menu.border_title is None

    asyncio.run(_run())


def test_question_card_titles_a_plain_question(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    app = CodingAgentApp(workspace=tmp_path)

    async def _run() -> None:
        async with app.run_test() as pilot:
            await pilot.pause()
            app.sink.interaction.expect("q-2")
            app._show_question(
                {"request_id": "q-2", "question": "Which name?", "choices": [], "kind": "question"}
            )
            await pilot.pause()

            menu = app.query_one("#slash-menu", SlashMenu)
            assert menu.has_class("question-menu")
            assert menu.border_title == "Question"
            assert str(menu.options[0].prompt) == " Which name?"
            assert "Type your answer" in str(menu.options[-1].prompt)

    asyncio.run(_run())


def test_ask_user_transcript_row_shows_the_question() -> None:
    assert tool_detail("ask_user", {"question": "Which database?", "choices": ["SQLite"]}) == "Which database?"
    assert tool_detail("ask_user", {}, '{"question": "Which database?", "choices": [') == "Which database?"
    assert tool_detail(
        "ask_user",
        {"questions": [{"id": "a", "question": "Which features?"}, {"id": "b", "question": "Which name?"}]},
    ) == "Which features? (+1 more)"


def test_permission_question_has_distinct_secure_design(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    app = CodingAgentApp(workspace=tmp_path)

    async def _run() -> None:
        async with app.run_test() as pilot:
            await pilot.pause()
            answer = app.sink.interaction.expect("approval-1")
            app._show_question(
                {
                    "request_id": "approval-1",
                    "question": "Allow bash command once?\n`uv run pytest`",
                    "choices": ["Allow once", "Deny"],
                    "default": "Allow once",
                    "kind": "approval",
                    "tool_name": "bash",
                }
            )
            await pilot.pause()

            menu = app.query_one("#approval-menu", SlashMenu)
            assert menu.has_class("permission-menu")
            assert menu.selected_value == "Allow once"
            assert menu.highlighted == menu._option_offset
            assert str(menu.options[0].prompt) == " Run this command?"
            assert menu.border_title == "Bash"
            assert "$ uv run pytest" in str(menu.options[1].prompt)
            assert "just this call" in str(menu.options[menu._option_offset].prompt)
            assert menu.region.bottom <= app.query_one("#composer").region.y
            assert app.query_one("#prompt").value == ""

            assert await pilot.click(menu, offset=(4, 4))
            await pilot.pause()
            assert answer.result() == "Allow once"
            assert app.query_one("#prompt").value == ""

    asyncio.run(_run())


def test_approval_enter_submits_highlighted_always_allow(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    app = CodingAgentApp(workspace=tmp_path)

    async def _run() -> None:
        async with app.run_test() as pilot:
            await pilot.pause()
            from coding_agent.addons.approvals import ApprovalAddon

            addon = ApprovalAddon(tmp_path, app.sink, approvals=ApprovalConfig())
            assert addon.approvals.mode == "ask"
            approval = asyncio.create_task(
                addon.before_tool(
                    tool_name="bash",
                    arguments={"command": "echo hi"},
                )
            )
            for _ in range(20):
                await pilot.pause()
                if app.query_one("#approval-menu", SlashMenu).display:
                    break
            else:
                raise AssertionError("approval menu did not appear")

            menu = app.query_one("#approval-menu", SlashMenu)
            assert menu._questions == ("Allow once", "Allow for session", "Always allow", "Deny")
            assert menu.selected_value == "Allow once"
            menu.move_selection(1)
            assert menu.selected_value == "Allow for session"
            menu.move_selection(1)
            assert menu.selected_value == "Always allow"

            request_id = app._pending_question_id
            assert request_id is not None
            answered = app.sink.interaction.pending[request_id]
            prompt = app.query_one("#prompt", PromptInput)
            assert prompt.submit_on_enter
            prompt.action_submit()
            await pilot.pause()

            assert answered.result() == "Always allow"
            assert await approval is None
            assert addon.approvals.mode == "always_allow"

            second = await addon.before_tool(
                tool_name="bash",
                arguments={"command": "echo again"},
            )
            assert second is None
            assert app._pending_question_id is None
            assert not app.query_one("#approval-menu", SlashMenu).display

    asyncio.run(_run())


def test_subagent_approval_question_uses_parent_approval_menu(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    app = CodingAgentApp(workspace=tmp_path)

    async def _run() -> None:
        async with app.run_test() as pilot:
            await pilot.pause()
            answer = app.sink.interaction.expect("child-approval-1")
            app.on_harness_event(
                ControlPlaneEvent(
                    "question_asked",
                    {
                        "request_id": "child-approval-1",
                        "question": "Allow bash command once?\n`uv run pytest`",
                        "choices": ["Allow once", "Deny"],
                        "default": "Allow once",
                        "kind": "approval",
                        "tool_name": "bash",
                        "agent_id": "child-1",
                        "parent_id": "parent-1",
                    },
                )
            )
            await pilot.pause()

            menu = app.query_one("#approval-menu", SlashMenu)
            assert menu.display
            assert app._pending_question_id == "child-approval-1"
            assert app._subagents["child-1"].events[-1][0] == "question_asked"

            assert await pilot.click(menu, offset=(4, 4))
            await pilot.pause()
            assert answer.result() == "Allow once"

    asyncio.run(_run())


def test_subagent_approval_closes_nested_screen_before_prompting(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    app = CodingAgentApp(workspace=tmp_path)

    async def _run() -> None:
        async with app.run_test() as pilot:
            await pilot.pause()
            record = SubagentRecord(
                agent_id="child-1",
                parent_id="parent-1",
                label="run tests",
                prompt="Run the test suite.",
            )
            app._subagents[record.agent_id] = record
            app.open_subagent(record)
            await pilot.pause()
            assert isinstance(app.screen, SubagentScreen)

            answer = app.sink.interaction.expect("child-approval-2")
            app.on_harness_event(
                ControlPlaneEvent(
                    "question_asked",
                    {
                        "request_id": "child-approval-2",
                        "question": "Allow bash command once?\n`pytest`",
                        "choices": ["Allow once", "Deny"],
                        "default": "Allow once",
                        "kind": "approval",
                        "tool_name": "bash",
                        "agent_id": "child-1",
                        "parent_id": "parent-1",
                    },
                )
            )
            await pilot.pause()

            assert not isinstance(app.screen, SubagentScreen)
            assert app.query_one("#approval-menu", SlashMenu).display
            assert app._pending_question_id == "child-approval-2"

            await app.answer_question("Deny")
            assert answer.result() == "Deny"

    asyncio.run(_run())


def test_reload_refreshes_config_without_clearing_conversation(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    app = CodingAgentApp(workspace=tmp_path)
    loaded: list[bool] = []
    built_with: dict[str, Any] = {}

    reloaded_agent = SimpleNamespace(
        session_id="current-session",
        harness=SimpleNamespace(
            child_tasks={},
            model_id="openai:reloaded-model",
            reasoning_effort=None,
            state=SimpleNamespace(context_limit=lambda _model_id: 64_000),
            find_addon=lambda _kind: None,
            shutdown_children=_no_children,
            inbox=FakeInbox(),
            submit=_no_submit,
        ),
        registry=SimpleNamespace(namespaces=lambda: ("openai",)),
        shutdown=_no_children,
        learning_loop=None,
        user_addons=no_user_addons(),
        **mcp_fields(),
    )

    def _load_provider_env(_workspace: Any) -> None:
        loaded.append(True)

    def _build_agent(**kwargs: Any) -> Any:
        built_with.update(kwargs)
        return reloaded_agent

    monkeypatch.setattr("coding_agent.tui.commands.load_provider_env", _load_provider_env)
    monkeypatch.setattr("coding_agent.tui.commands.build_agent", _build_agent)

    async def _run() -> None:
        async with app.run_test() as pilot:
            await pilot.pause()
            built_with.clear()
            app._agent = SimpleNamespace(
                session_id="current-session",
                learning_loop=None,
                harness=SimpleNamespace(
                    child_tasks={}, reasoning_effort="high", shutdown_children=_no_children, inbox=FakeInbox(), submit=_no_submit
                ),
                shutdown=_no_children,
                user_addons=no_user_addons(),
                dispose_user_addons=lambda: None,
                **mcp_fields(),
            )
            app._mount_transcript(UserMessage("Keep this conversation"))
            await pilot.pause()

            await app._command_manager.run("/reload")
            await pilot.pause()

            assert loaded == [True]
            assert built_with["session_id"] == "current-session"
            assert app._agent is reloaded_agent
            assert app._agent.harness.reasoning_effort == "high"
            assert len(app.query(".user-message")) == 1
            assert app._ui_state.model_id == "openai:reloaded-model"

    asyncio.run(_run())


def test_reasoning_usage_without_summary_skips_reasoning_block(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    app = CodingAgentApp(workspace=tmp_path)

    async def _run() -> None:
        async with app.run_test() as pilot:
            await pilot.pause()
            assert app._presenter is not None
            app._presenter.handle("run_started", {"model_id": "openai:gpt-5.4-mini"})
            app._presenter.handle(
                "usage",
                {
                    "prompt_tokens": 10,
                    "completion_tokens": 5,
                    "reasoning_tokens": 2,
                    "total_tokens": 15,
                },
            )
            await pilot.pause()
            assert not app.query(ReasoningWidget)

    asyncio.run(_run())


async def _no_children() -> None:
    return None


def _no_submit(op: object) -> bool:
    del op
    return False


@pytest.mark.slow
def test_slash_menu_and_commands(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    app = CodingAgentApp(workspace=tmp_path)

    class FakeState:
        def context_limit(self, model_id: str) -> int:
            del model_id
            return 128_000

    class FakeAgent:
        learning_store = None
        session_store = None

        async def shutdown(self) -> None:
            return None

        def __init__(self) -> None:
            self.session_id = "old-session"
            self.harness = SimpleNamespace(
                model_id="openai:gpt-4o-mini",
                reasoning_effort=None,
                session_id="old-session",
                state=FakeState(),
                child_tasks={},
                shutdown_children=_no_children,
                inbox=FakeInbox(),
                tool_schemas=list,
            )
            self.learning_loop = None
            self.compacted = False
            self.skills = SimpleNamespace(catalog=SimpleNamespace(entries=[], tokens=0))
            self.plugins = SimpleNamespace(plugins=[])
            self.config = SimpleNamespace(personality="direct", skills=SimpleNamespace(enabled=True))
            self.user_addons = no_user_addons()

        def apply_system_prompt(self) -> None:
            return None

        def bind_session(self, session_id: str) -> None:
            self.session_id = session_id
            self.harness.session_id = session_id

        async def compact_conversation(self) -> tuple[int, int]:
            self.compacted = True
            return (14, 9)

        async def context_report(self):
            return build_context_report(
                [
                    Message(role="system", content="sys"),
                    Message(role="user", content="hello"),
                    Message(
                        role="assistant",
                        content="",
                        tool_calls=[
                            {
                                "id": "c1",
                                "type": "function",
                                "function": {"name": "read_file", "arguments": "{}"},
                            }
                        ],
                    ),
                    Message(role="tool", content="file contents " * 40, tool_call_id="c1"),
                ],
                context_limit=128_000,
            )

    async def _run() -> None:
        async with app.run_test() as pilot:
            await pilot.pause()
            await app.workers.wait_for_complete()
            fake = FakeAgent()
            app._agent = fake  # type: ignore[assignment]
            app._model_options = (
                ModelOption("openai:gpt-5.6-luna", "gpt-5.6-luna", "openai · responses"),
                ModelOption("openai:gpt-5.6-sol", "gpt-5.6-sol", "openai · responses"),
            )

            prompt = app.query_one("#prompt")
            prompt.value = "/mo"  # type: ignore[attr-defined]
            await pilot.pause()
            assert app.query_one("#slash-menu", SlashMenu).display
            await pilot.press("tab")
            assert prompt.value == "/model"  # type: ignore[attr-defined]

            prompt.value = "/model 5.6-luna"  # type: ignore[attr-defined]
            await pilot.pause()
            assert app.query_one("#slash-menu", SlashMenu).display
            await pilot.press("tab")
            assert prompt.value == "/model openai:gpt-5.6-luna"  # type: ignore[attr-defined]

            prompt.value = "/model "  # type: ignore[attr-defined]
            await pilot.pause()
            menu = app.query_one("#slash-menu", SlashMenu)
            assert menu.selected_index == 0
            await pilot.press("down")
            assert menu.selected_index == 1
            await pilot.press("up")
            assert menu.selected_index == 0
            await pilot.press("enter")
            await pilot.pause()
            assert fake.harness.model_id == "openai:gpt-5.6-luna"
            assert app._ui_state.model_id == "openai:gpt-5.6-luna"
            overlay = app.screen.query_one("#composer-overlay", ComposerOverlay)
            assert overlay.display
            assert "Model switched to gpt-5.6-luna" in overlay.title
            assert "ctrl+q" in overlay.hint

            prompt.value = "/personality "  # type: ignore[attr-defined]
            await pilot.pause()
            assert menu.display
            await pilot.press("down")
            await pilot.press("down")
            await pilot.press("enter")
            await pilot.pause()
            assert fake.config.personality == "caveman"
            assert "Personality set to Caveman" in overlay.title

            prompt.value = "/effort "  # type: ignore[attr-defined]
            await pilot.pause()
            assert menu.display
            assert menu.selected_value == "/effort default"
            await pilot.press("down")
            await pilot.press("enter")
            await pilot.pause()
            assert fake.harness.reasoning_effort == "none"

            prompt.value = "/effort xh"  # type: ignore[attr-defined]
            await pilot.pause()
            assert menu.selected_value == "/effort xhigh"
            await pilot.press("enter")
            await pilot.pause()
            assert fake.harness.reasoning_effort == "xhigh"

            await app._run_slash_command("/effort")
            await pilot.pause()
            assert app.screen.choice.id == "xhigh"
            await pilot.press("escape")
            await pilot.pause()

            await app._run_slash_command("/effort default")
            assert fake.harness.reasoning_effort is None
            overlay = app.screen.query_one("#composer-overlay", ComposerOverlay)
            assert "Reasoning effort set to Default" in overlay.title
            assert "ctrl+q" in overlay.hint

            await app._run_slash_command("/compact")
            await pilot.pause()
            assert fake.compacted

            opened: list[object] = []
            app.push_screen = lambda screen, *args: opened.append(screen)  # type: ignore[method-assign]
            await app._run_slash_command("/context")
            assert opened and opened[0].__class__.__name__ == "ContextModal"

            opened.clear()
            app._busy = True
            await app._run_slash_command("/context")
            assert opened and opened[0].__class__.__name__ == "ContextModal"
            app._busy = False

            opened.clear()
            await app._run_slash_command("/diff")
            assert opened and opened[0].__class__.__name__ == "DiffModal"

            opened.clear()
            await app._run_slash_command("/learning")
            assert opened and opened[0].__class__.__name__ == "LearningModal"

            opened.clear()
            await app._run_slash_command("/new")
            assert fake.session_id != "old-session"
            assert fake.harness.session_id == fake.session_id

    asyncio.run(_run())


def test_slash_compact_refreshes_footer_from_compaction_event(tmp_path: Path) -> None:
    app = CodingAgentApp(workspace=tmp_path)

    class FakeAgent:
        user_addons = no_user_addons()
        learning_store = None
        async def shutdown(self) -> None:
            return None

        def __init__(self, plane: TextualEventSink) -> None:
            self.plane = plane
            self.session_id = "s"
            self.harness = SimpleNamespace(
                model_id="openai:gpt-4o-mini",
                session_id="s",
                child_tasks={},
                shutdown_children=_no_children,
                inbox=FakeInbox(),
                submit=_no_submit,
            )
            self.learning_loop = None

        async def compact_conversation(self) -> tuple[int, int]:
            await self.plane.emit(
                "compaction_started",
                {"turn": 0, "message_count": 40, "manual": True},
            )
            await self.plane.emit(
                "compaction_completed",
                {
                    "turn": 0,
                    "message_count_before": 40,
                    "message_count_after": 12,
                    "estimated_tokens_before": 90_000,
                    "estimated_tokens_after": 30_000,
                    "context_limit": 120_000,
                    "manual": True,
                },
            )
            return (40, 12)

    async def _run() -> None:
        async with app.run_test() as pilot:
            await pilot.pause()
            app._agent = FakeAgent(app.sink)  # type: ignore[assignment]
            app.reset_session_chrome(SessionChrome(context_limit=120_000, tokens_used=90_000))
            assert "75% context" in _footer_text(app)
            app._presenter._on_compaction_started({"message_count": 40})
            overlay = app.screen.query_one("#composer-overlay", ComposerOverlay)
            assert overlay.display
            assert overlay.title == "Starting compaction · 40 messages"
            assert overlay._hide_timer is None
            assert not overlay.can_focus
            assert app.focused is app.query_one("#prompt")
            await app._run_slash_command("/compact")
            await pilot.pause()

            metrics = app._ui_state.metrics
            assert metrics.tokens_used == 30_000
            assert metrics.context_left == 90_000
            assert metrics.utilization == 0.25
            footer = _footer_text(app)
            assert "25% context" in footer
            overlay = app.screen.query_one("#composer-overlay", ComposerOverlay)
            assert overlay.display
            assert "Compacted · 40 → 12 messages" in overlay.title
            assert "ctrl+q" in overlay.hint
            assert overlay._hide_timer is not None
            assert "75% context" not in footer
            assert "████░░░░░░░░░░░░░░" in footer

    asyncio.run(_run())


def test_manual_compaction_persists_recent_messages(tmp_path: Path) -> None:
    class CapturingEventSink:
        def __init__(self) -> None:
            self.events: list[tuple[str, dict[str, Any]]] = []

        async def emit(self, event_type: str, payload: dict[str, Any]) -> None:
            self.events.append((event_type, payload))

        def subscribe(self, listener: Any) -> Any:
            del listener
            return lambda: None

    class SummaryRegistry:
        def __init__(self) -> None:
            self.model_ids: list[str] = []

        async def stream(self, model_id: str, messages, tools, **kwargs):
            del messages, tools, kwargs
            self.model_ids.append(model_id)
            yield StreamEvent(type="text_delta", delta="- user sent twelve numbered messages")
            yield StreamEvent(type="done")

    sink = CapturingEventSink()
    registry = SummaryRegistry()
    config = CodingAgentConfig(learning=LearningConfig(enabled=False))
    config = config.model_copy(
        update={
            "harness": config.harness.model_copy(
                update={"compaction_keep_recent_tools": 8}
            )
        }
    )
    agent = CodingAgent(
        registry=registry,  # type: ignore[arg-type]
        model_id="openai:gpt-4o-mini",
        workspace=tmp_path,
        sink=sink,
        config=config,
        tools=[],
    )
    messages = [Message(role="system", content="system")]
    messages.append(Message(role="user", content="message 0"))
    messages.extend(Message(role="assistant", content=f"message {i}") for i in range(1, 12))

    async def _run() -> None:
        await agent.persistence.save_conversation(
            session_id=agent.session_id,
            messages=messages,
        )
        assert await agent.compact_conversation() == (13, 11)
        saved = await agent.persistence.load_conversation(session_id=agent.session_id)
        assert len(saved) == 11
        assert saved[0].role == "system"
        assert saved[1].content == "message 0"
        assert str(saved[2].content).startswith(COMPACTED_CONTEXT_MARK)
        assert "- user sent twelve numbered messages" in str(saved[2].content)
        assert saved[-1].content == "message 11"

    asyncio.run(_run())
    assert registry.model_ids == ["openai:gpt-4o-mini"]
    assert [event for event, _ in sink.events] == [
        "compaction_started",
        "usage",
        "compaction_completed",
    ]
    completed = sink.events[-1][1]
    assert completed["manual"] is True
    assert completed["message_count_before"] == 13
    assert completed["message_count_after"] == 11
    assert isinstance(completed["estimated_tokens_before"], int)
    assert isinstance(completed["estimated_tokens_after"], int)
    assert completed["context_limit"] == agent.harness.state.context_limit("openai:gpt-4o-mini")


def test_context_modal_shows_breakdown_and_extensions() -> None:
    report = build_context_report(
        [
            Message(role="system", content="sys"),
            Message(role="user", content="hello there"),
            Message(
                role="assistant",
                content="",
                tool_calls=[
                    {
                        "id": "c1",
                        "type": "function",
                        "function": {"name": "bash", "arguments": "{}"},
                    }
                ],
            ),
            Message(role="tool", content="command output " * 30, tool_call_id="c1"),
        ],
        context_limit=128_000,
    )

    class Host(PaletteVariables, App):
        def on_mount(self) -> None:
            self.push_screen(ContextModal(report, skills=("review",), skill_tokens=1, plugins=("example",),
                                          tool_tokens=40, tool_count=2))

    async def _run() -> None:
        async with Host().run_test() as pilot:
            await pilot.pause()
            modal = pilot.app.screen
            assert isinstance(modal, ContextModal)
            overview = str(modal.query_one("#context-meters").render())
            assert f"~{report.stored_tokens + 40:,} / 128,000 tokens" in overview
            assert "Tool results" in overview and "Tool schemas   ~40" in overview
            assert "Remaining" in overview and overview.count("□") > 0
            assert "■ review" in overview and "Skills" in overview
            assert "□ example" in overview and "1 enabled" in overview
            assert "token cost unavailable" in overview
            assert "exclude tool schemas" not in overview
            assert not modal.query("#context-list")
            assert not modal.query("#context-buckets")

    asyncio.run(_run())


def test_context_overview_handles_unknown_and_exceeded_limits() -> None:
    unknown = ContextModal(build_context_report([Message(role="user", content="hello")]))
    assert "limit unknown" in unknown._render_meters().plain
    assert "Remaining" not in unknown._render_meters().plain

    exceeded = ContextModal(build_context_report([Message(role="user", content="x" * 80)], context_limit=10))
    text = exceeded._render_meters().plain
    assert "200.0%" in text
    assert "Remaining       ~0" in text
    assert text.count("■ ") == 101


def test_patch_events_render_a_diff_card_in_place(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    app = CodingAgentApp(workspace=tmp_path)

    arguments = {
        "path": "src/greeting.py",
        "old_str": 'def greet():\n    return "hello"\n',
        "new_str": 'def greet(name):\n    return f"hello {name}"\n',
        "replace_all": False,
    }

    async def _run() -> None:
        async with app.run_test() as pilot:
            await pilot.pause()
            assert app._presenter is not None
            app._presenter.handle(
                "tool_call_started",
                {"tool_call_id": "patch-1", "tool_name": "patch"},
            )
            app._presenter.handle(
                "tool_execution_started",
                {
                    "tool_call_id": "patch-1",
                    "tool_name": "patch",
                    "arguments": arguments,
                },
            )
            await pilot.pause()

            widget = app.query_one(PatchDiffWidget)
            diff = widget._diff()
            assert widget.status == "running"
            assert widget.collapsed
            assert widget.arguments["path"] == "src/greeting.py"
            assert diff_stats(diff) == (2, 2)
            assert '-    return "hello"' in diff
            assert '+    return f"hello {name}"' in diff
            header = str(widget.query_one(".tool-call-label").render())
            assert header.startswith("Update greeting.py")
            assert "+2 -2" in header

            widget.scroll_visible()
            await pilot.pause()
            await pilot.click(widget.query_one(".tool-call-header"))
            await pilot.pause()
            assert widget.collapsed
            assert not isinstance(app.screen, ToolCallModal)

            app._presenter.handle(
                "tool_execution_completed",
                {
                    "tool_call_id": "patch-1",
                    "tool_name": "patch",
                    "result": "patched src/greeting.py (1 replacement(s), +7 bytes)",
                },
            )
            await pilot.pause()
            app.set_assistant("Patched greeting.py.", new=True)
            await pilot.pause()
            assert app.query_one(PatchDiffWidget) is widget
            assert widget.status == "done"
            await pilot.click(widget.query_one(".tool-call-header"))
            await pilot.pause()
            assert not widget.collapsed
            assert '+    return f"hello {name}"' in _static_text(widget._body)
            await pilot.click(widget.query_one(".tool-call-header"), times=2)
            await pilot.pause()
            assert isinstance(app.screen, ToolCallModal)
            detail = _static_text(app.screen.query_one("#tool-detail", Static))
            assert '+     return f"hello {name}"' in detail
            assert "patched src/greeting.py" in detail

    asyncio.run(_run())


PNG_1X1 = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)


def _write_png(path: Path, name: str = "shot.png") -> Path:
    image = path / name
    image.write_bytes(PNG_1X1)
    return image


def test_dropped_image_paths_detects_quoted_and_file_urls(tmp_path: Path) -> None:
    shot = _write_png(tmp_path, "my shot.png")
    other = _write_png(tmp_path, "other.png")
    notes = tmp_path / "notes.txt"
    notes.write_text("hello")

    assert dropped_image_paths(f'"{shot}"\n') == [shot.resolve()]
    assert dropped_image_paths(f"file://{shot}") == [shot.resolve()]
    assert dropped_image_paths(f'"{shot}" "{other}"') == [shot.resolve(), other.resolve()]
    assert dropped_image_paths(f"{shot}\n{other}") == [shot.resolve(), other.resolve()]
    assert dropped_image_paths(str(notes)) == []
    assert dropped_image_paths(f"please look at {shot}") == []
    assert dropped_image_paths("just a sentence") == []


def test_dropped_image_paths_ignores_tilde_when_home_is_unknown(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("HOME", raising=False)
    monkeypatch.delenv("USERPROFILE", raising=False)
    assert dropped_image_paths('File "~/.local/bin/symphony", line 10\n^C') == []


def test_build_user_content_keeps_string_without_images() -> None:
    assert build_user_content("hello", ()) == "hello"


def test_build_user_content_interleaves_markers(tmp_path: Path) -> None:
    shot = _write_png(tmp_path)
    image = ImageAttachment.from_path(shot, "[Image 1]")
    content = build_user_content("Look at [Image 1] please", (image,))
    assert content[0] == {"type": "text", "text": "Look at "}
    assert content[1]["type"] == "image"
    assert content[1]["filename"] == "shot.png"
    assert content[1]["data"] == base64.b64encode(PNG_1X1).decode("ascii")
    assert content[2] == {"type": "text", "text": " please"}


def test_display_from_content_rebuilds_clickable_markers() -> None:
    content = [
        {"type": "text", "text": "Look at "},
        {
            "type": "image",
            "media_type": "image/png",
            "data": "aaa",
            "filename": "shot.png",
        },
        {"type": "text", "text": "please"},
    ]
    text, images = display_from_content(content)
    assert text == "Look at [Image 1] please"
    assert images[0].filename == "shot.png"
    assert images[0].marker == "[Image 1]"


def test_image_summary_reads_the_png_header() -> None:
    image = ImageAttachment(
        marker="[Image 1]",
        filename="shot.png",
        media_type="image/png",
        data=base64.b64encode(PNG_1X1).decode("ascii"),
        path="/tmp/shot.png",
    )
    assert image_summary(image) == f"/tmp/shot.png\n1 × 1 px\nimage/png · {len(PNG_1X1):,} bytes"


def test_subagent_card_opens_nested_session_screen(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    app = CodingAgentApp(workspace=tmp_path)

    async def _run() -> None:
        async with app.run_test() as pilot:
            await pilot.pause()
            app.set_thinking("Thinking…")
            await pilot.pause()
            thinking_before = str(app._thinking.render()) if app._thinking is not None else ""
            app.add_tool("spawn-1", "spawn_agent")
            app.update_tool(
                "spawn-1",
                arguments={
                    "prompt": "Inspect auth.py and summarize the login flow.",
                    "label": "inspect auth",
                },
                status="running",
            )
            app.on_harness_event(
                ControlPlaneEvent(
                    "agent_spawned",
                    {
                        "child_id": "child-1",
                        "agent_id": "parent-1",
                        "label": "inspect auth",
                        "prompt": "Inspect auth.py and summarize the login flow.",
                        "model_id": "openai:gpt-5.6-luna",
                    },
                )
            )
            widget = app._tools["spawn-1"]
            assert isinstance(widget, SubagentWidget)
            assert widget.record is not None
            assert widget.record.agent_id == "child-1"

            app.on_harness_event(
                ControlPlaneEvent(
                    "run_started",
                    {
                        "agent_id": "child-1",
                        "parent_id": "parent-1",
                        "model_id": "openai:gpt-5.6-luna",
                    },
                )
            )
            app.on_harness_event(
                ControlPlaneEvent(
                    "tool_execution_started",
                    {
                        "agent_id": "child-1",
                        "parent_id": "parent-1",
                        "tool_name": "read_file",
                        "arguments": {"path": "auth.py"},
                    },
                )
            )
            assert app._thinking is not None
            assert str(app._thinking.render()) == thinking_before
            assert widget.record.tools[0]["name"] == "read_file"

            widget.scroll_visible()
            await pilot.pause()
            assert await pilot.click(widget.query_one(".tool-call-header"))
            await pilot.pause()
            assert isinstance(app.screen, SubagentScreen)
            assert app.screen.record.label == "inspect auth"
            assert app.screen.record.tools[0]["name"] == "read_file"
            assert app.screen.query_one(TopBar)
            assert app.screen.query_one(UserMessage)
            assert app.screen._tools
            tool = next(iter(app.screen._tools.values()))
            assert tool.tool_name == "read_file"

            app.on_harness_event(
                ControlPlaneEvent(
                    "text_delta",
                    {
                        "agent_id": "child-1",
                        "parent_id": "parent-1",
                        "delta": "Auth uses JWT cookies.",
                    },
                )
            )
            await pilot.pause()
            assert "JWT cookies" in app.screen.record.output_text

            app.on_harness_event(
                ControlPlaneEvent(
                    "agent_completed",
                    {
                        "child_id": "child-1",
                        "agent_id": "parent-1",
                        "output_text": "Auth uses JWT cookies.",
                    },
                )
            )
            await pilot.pause()
            assert app.screen.record.status == "completed"
            await pilot.press("escape")
            await pilot.pause()
            assert not isinstance(app.screen, SubagentScreen)

    asyncio.run(_run())


def test_parallel_subagent_rows_bind_by_label(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    app = CodingAgentApp(workspace=tmp_path)

    async def _run() -> None:
        async with app.run_test() as pilot:
            await pilot.pause()
            app.add_tool("spawn-auth", "spawn_agent")
            app.update_tool(
                "spawn-auth",
                arguments={"prompt": "Inspect auth.py", "label": "auth"},
                status="running",
            )
            app.add_tool("spawn-db", "spawn_agent")
            app.update_tool(
                "spawn-db",
                arguments={"prompt": "Inspect db.py", "label": "db"},
                status="running",
            )
            app.on_harness_event(
                ControlPlaneEvent(
                    "agent_spawned",
                    {
                        "child_id": "child-db",
                        "agent_id": "parent-1",
                        "label": "db",
                        "prompt": "Inspect db.py",
                    },
                )
            )
            app.on_harness_event(
                ControlPlaneEvent(
                    "agent_spawned",
                    {
                        "child_id": "child-auth",
                        "agent_id": "parent-1",
                        "label": "auth",
                        "prompt": "Inspect auth.py",
                    },
                )
            )
            await pilot.pause()
            auth = app._tools["spawn-auth"]
            db = app._tools["spawn-db"]
            assert isinstance(auth, SubagentWidget)
            assert isinstance(db, SubagentWidget)
            assert auth.record is not None and auth.record.agent_id == "child-auth"
            assert db.record is not None and db.record.agent_id == "child-db"

    asyncio.run(_run())


def test_live_group_starts_folded_under_one_counted_header(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    app = CodingAgentApp(workspace=tmp_path)

    async def _run() -> None:
        async with app.run_test() as pilot:
            await pilot.pause()
            for index in range(12):
                call_id = f"read-{index}"
                app.add_tool(call_id, "read_file")
                app.update_tool(
                    call_id,
                    arguments={"path": f"src/f{index}.py"},
                    status="running",
                )
                app.update_tool(call_id, status="done", result="ok")
            await pilot.pause()

            assert not list(app.query(ToolCallWidget))
            group = app.query_one(ToolCallSummary)
            assert not group.is_expanded
            assert group.render().plain == "Read 12 files"
            group.toggle()
            assert "Read f7.py" in group.render().plain
            group.toggle()

            app.set_assistant("Inspecting the CSS for spacing issues.", new=True)
            await pilot.pause()

            summaries = list(app.query(ToolCallSummary))
            assert summaries == [group]
            assert not group.is_expanded
            assert summaries[0].count == 12
            assert summaries[0].call_ids == [
                f"read-{index}" for index in range(12)
            ]
            rendered = summaries[0].render().plain
            assert "Read 12 files" in rendered
            assert "src/f7.py" not in rendered

    asyncio.run(_run())


def test_explored_splits_on_interleaved_text(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    app = CodingAgentApp(workspace=tmp_path)

    async def _run() -> None:
        async with app.run_test() as pilot:
            await pilot.pause()
            for index in range(3):
                call_id = f"a-{index}"
                app.add_tool(call_id, "read_file")
                app.update_tool(
                    call_id, arguments={"path": f"a{index}.py"}, status="done", result="ok"
                )
            await pilot.pause()
            first = app.query_one(ToolCallSummary)
            assert first.call_ids == ["a-0", "a-1", "a-2"]
            assert not first.is_expanded

            app.set_assistant("The emoji width is the culprit.", new=True)
            await pilot.pause()
            assert list(app.query(ToolCallSummary)) == [first]
            assert not first.is_expanded

            app.finish_assistant()
            for index in range(5):
                call_id = f"b-{index}"
                app.add_tool(call_id, "read_file")
                app.update_tool(
                    call_id, arguments={"path": f"b{index}.py"}, status="done", result="ok"
                )
            await pilot.pause()
            second = list(app.query(ToolCallSummary))[-1]
            assert second is not first
            assert not second.is_expanded

            app.set_assistant("Spacing is now correct.", new=True)
            await pilot.pause()
            summaries = list(app.query(ToolCallSummary))
            assert [summary.call_ids for summary in summaries] == [
                ["a-0", "a-1", "a-2"],
                ["b-0", "b-1", "b-2", "b-3", "b-4"],
            ]
            assert not list(app.query(ToolCallWidget))
            messages = [item.message_text for item in app.query(AssistantMessage)]
            assert "The emoji width is the culprit." in messages
            assert "Spacing is now correct." in messages
            assert all("SYMPHONY" not in str(item.render()) for item in app.query(AssistantMessage))

    asyncio.run(_run())


def test_explored_splits_on_reasoning(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    app = CodingAgentApp(workspace=tmp_path)

    async def _run() -> None:
        async with app.run_test() as pilot:
            await pilot.pause()
            for index in range(3):
                call_id = f"a-{index}"
                app.add_tool(call_id, "read_file")
                app.update_tool(
                    call_id, arguments={"path": f"a{index}.py"}, status="done", result="ok"
                )
            app.set_reasoning("Considering the next batch.", new=True)
            app.finish_reasoning()
            for index in range(5):
                call_id = f"b-{index}"
                app.add_tool(call_id, "read_file")
                app.update_tool(
                    call_id, arguments={"path": f"b{index}.py"}, status="done", result="ok"
                )
            await pilot.pause()

            summaries = list(app.query(ToolCallSummary))
            assert [summary.call_ids for summary in summaries] == [
                ["a-0", "a-1", "a-2"],
                [f"b-{index}" for index in range(5)],
            ]
            assert [summary.is_expanded for summary in summaries] == [False, False]
            assert not list(app.query(ToolCallWidget))

    asyncio.run(_run())


def test_explored_rows_track_running_calls_in_place(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    app = CodingAgentApp(workspace=tmp_path)
    call_ids = [f"call-{index}" for index in range(5)]

    async def _run() -> None:
        async with app.run_test() as pilot:
            await pilot.pause()
            for index, call_id in enumerate(call_ids):
                app.add_tool(call_id, "read_file")
                app.update_tool(call_id, arguments={"path": f"f{index}.py"}, status="running")
            await pilot.pause()
            group = app.query_one(ToolCallSummary)
            assert group.call_ids == call_ids
            assert [call.status for call in group.calls] == ["running"] * 5
            assert not list(app.query(ToolCallWidget))

            app.update_tool("call-3", status="done", result="ok")
            app.update_tool("call-4", status="done", result="ok")
            await pilot.pause()
            assert list(app.query(ToolCallSummary)) == [group]
            assert [call.status for call in group.calls] == ["running"] * 3 + ["done"] * 2

            app.set_assistant("Checking the topbar layout.", new=True)
            await pilot.pause()
            assert not group.is_expanded

            app.update_tool("call-1", status="done", result="ok")
            app.update_tool("call-0", status="failed", result="boom")
            await pilot.pause()
            assert list(app.query(ToolCallSummary)) == [group]
            assert group.call_ids == call_ids
            assert [call.status for call in group.calls] == [
                "failed",
                "done",
                "running",
                "done",
                "done",
            ]
            assert "1 failed" in group.render().plain

    asyncio.run(_run())


@pytest.mark.parametrize("flush_before_completion", [False, True])
def test_final_output_collects_work_and_keeps_answer_and_metrics(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, flush_before_completion: bool
) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    app = CodingAgentApp(workspace=tmp_path)

    async def _run() -> None:
        async with app.run_test() as pilot:
            app.set_reasoning("## Inspecting files\n\nReasoning body stays visible")
            app.finish_reasoning()
            for index in range(12):
                app.add_tool(str(index), "read_file")
                app.update_tool(str(index), status="done", result="content")
            app.set_assistant("Finished the requested changes.")
            app.finish_assistant()
            if flush_before_completion:
                await pilot.pause()
            group = next(item for item in app._process.timeline_items() if isinstance(item, ToolCallSummary))
            metrics = "3m 12s (↑1.62M ↓7.03k) · 44 model calls · 56 tool calls"
            app.finish_process(metrics, verb="Worked", duration="3m 12s")
            app.finish_process(metrics)

            await pilot.pause()

            summary = app.query_one(CompletedRunSummary)
            assert not list(app.query(ReasoningWidget))
            assert list(app.query(ToolCallSummary)) == [summary]
            assert summary.count == 12
            assert summary.render().plain == "Worked for 3m 12s"
            assert not summary.is_expanded
            assert summary.entries[0].content == "## Inspecting files\n\nReasoning body stays visible"
            assert group not in app._process.timeline_items()
            await pilot.click(summary)
            await pilot.pause()
            assert summary.is_expanded
            completions = list(app.query(".process-complete"))
            assert len(completions) == 1
            assert metrics in str(completions[0].render())
            assert app._assistant is not None
            assert "Finished the requested changes." in app._assistant.message_text
            assert "SYMPHONY" not in str(app._assistant.render())

    asyncio.run(_run())


@pytest.mark.parametrize("event_type", ["run_failed", "run_cancelled", "run_limit_exceeded"])
def test_unsuccessful_run_keeps_work_visible(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, event_type: str
) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    app = CodingAgentApp(workspace=tmp_path)

    async def _run() -> None:
        async with app.run_test() as pilot:
            await pilot.pause()
            app._presenter.handle("run_started", {})
            app.set_reasoning("Work before interruption")
            app.finish_reasoning()
            app.add_tool("read", "read_file")
            app.update_tool("read", status="done", result="content")
            await pilot.pause()
            group = app.query_one(ToolCallSummary)
            app._presenter.handle(event_type, {"message": "interrupted"})
            await pilot.pause()
            assert not list(app.query(CompletedRunSummary))
            assert app.query_one(ToolCallSummary) is group
            assert app.query_one(ReasoningWidget).reasoning_text == "Work before interruption"
            completions = list(app.query(".process-complete"))
            assert len(completions) == 1
            if event_type == "run_failed":
                assert "interrupted" in str(completions[0].render())

    asyncio.run(_run())


def test_explored_renders_folded_tool_snapshots_inline(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    app = CodingAgentApp(workspace=tmp_path)

    async def _run() -> None:
        async with app.run_test() as pilot:
            await pilot.pause()
            for index in range(3):
                call_id = f"read-{index}"
                app.add_tool(call_id, "read_file")
                app.update_tool(
                    call_id, arguments={"path": f"src/f{index}.py"}, status="running"
                )
                app.update_tool(call_id, status="done", result="alpha\nbeta")
            app.set_assistant("Checking the topbar layout.", new=True)
            await pilot.pause()

            summaries = list(app.query(ToolCallSummary))
            assert len(summaries) == 1
            summary = summaries[0]
            assert summary.call_ids == ["read-0", "read-1", "read-2"]
            closed = summary.render().plain
            assert closed.startswith("Read 3 files")
            assert "[" not in closed
            assert "]" not in closed

            assert await pilot.click(summary)
            await pilot.pause()
            rendered = summary.render().plain
            assert rendered.startswith("Read 3 files")
            assert "Read f0.py" in rendered
            assert "Read f1.py" in rendered
            assert "Read f2.py" in rendered
            assert "Read 2 lines" not in rendered

    asyncio.run(_run())


def _span_colour(rendered: Text, fragment: str, after: int) -> Style:
    for span in rendered.spans:
        if span.start >= after and rendered.plain[span.start : span.end] == fragment:
            assert isinstance(span.style, Style)
            return span.style
    raise AssertionError(f"no span renders {fragment!r}")


def _hex(style: Style) -> str:
    assert style.color is not None and style.color.triplet is not None
    return style.color.triplet.hex.upper()


def test_expanded_explored_rows_split_guide_verb_and_args(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    app = CodingAgentApp(workspace=tmp_path)

    async def _run() -> None:
        async with app.run_test() as pilot:
            await pilot.pause()
            for index, status in enumerate(("done", "failed")):
                call_id = f"read-{index}"
                app.add_tool(call_id, "read_file")
                app.update_tool(
                    call_id, arguments={"path": f"src/f{index}.py"}, status="running"
                )
                result = "alpha" if status == "done" else "error: missing"
                app.update_tool(call_id, status=status, result=result)
            app.set_assistant("Checking.", new=True)
            await pilot.pause()

            summary = app.query_one(ToolCallSummary)
            closed_height = summary.region.height
            assert await pilot.click(summary)
            await pilot.pause()
            assert summary.is_expanded
            assert summary.region.height == closed_height + 2

            rendered = summary.render()
            header, *rows = rendered.plain.split("\n")
            assert header.startswith("Read 2 files")
            assert rows == ["├ Read f0.py", "└ Read f1.py"]
            assert "●" not in rendered.plain and "○" not in rendered.plain

            after = len(header)
            muted = SYMPHONY_COLORS["muted"].upper()
            foreground_muted = SYMPHONY_COLORS["subtext"].upper()
            danger = SYMPHONY_COLORS["keyword"].upper()
            guide = _span_colour(rendered, "├", after)
            verb = _span_colour(rendered, "Read", after)
            args = _span_colour(rendered, " f0.py", after)
            failed_verb = _span_colour(rendered, "Read", rendered.plain.index("└"))
            assert _hex(guide) == muted
            assert _hex(args) == muted
            assert _hex(verb) == foreground_muted
            assert _hex(failed_verb) == danger
            for style in (guide, verb, args, failed_verb):
                assert not style.dim
                assert style.bold is False

            summary.focus()
            await pilot.press("enter")
            await pilot.pause()
            assert not summary.is_expanded
            assert summary.region.height == closed_height
            assert summary.render().plain == header

    asyncio.run(_run())


def test_assistant_markdown_is_selectable_as_rendered_text(tmp_path: Path) -> None:
    app = CodingAgentApp(workspace=tmp_path)

    async def _run() -> None:
        async with app.run_test() as pilot:
            await pilot.pause()
            assistant = AssistantMessage("answer **bold**\n\n- item")
            app.mount_transcript(assistant)
            await pilot.pause()

            rendered = app.screen.get_selected_text()
            assert rendered is None
            selected = assistant.query_one(Block).get_selection(
                Selection(Offset(0, 0), Offset(80, 2))
            )
            assert selected is not None
            assert selected[0].startswith("answer bold\n\n")
            assert "item" in selected[0]

    asyncio.run(_run())


def test_fatal_error_exits_with_one_line(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    app = CodingAgentApp(workspace=tmp_path)

    async def _run() -> None:
        async with app.run_test() as pilot:
            await pilot.pause()
            app._exception = RuntimeError("selection failed\nline two")
            app._fatal_error()

    with pytest.raises(RuntimeError, match="selection failed"):
        asyncio.run(_run())

    captured = capsys.readouterr()
    rendered = captured.err + captured.out
    assert "Symphony crashed: RuntimeError: selection failed" in rendered
    assert "Traceback" not in rendered
    assert "line two" not in rendered


def test_selection_below_one_line_tool_summary_is_empty(tmp_path: Path) -> None:
    app = CodingAgentApp(workspace=tmp_path)

    async def _run() -> None:
        async with app.run_test() as pilot:
            await pilot.pause()
            tool = make_tool_widget("read-0", "read_file")
            tool.set_arguments({"path": "notes.md"})
            tool.set_result("ok")
            summary = ToolCallSummary([tool.snapshot()])
            app.mount_transcript(summary)
            await pilot.pause()

            selected = summary.get_selection(Selection(Offset(12, 1), Offset(71, 1)))
            assert selected == ("", "\n")

    asyncio.run(_run())


def test_history_keeps_full_conversation_visible(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    app = CodingAgentApp(workspace=tmp_path)

    async def _run() -> None:
        async with app.run_test() as pilot:
            await pilot.pause()
            for index in range(3):
                app.mount_transcript(UserMessage(f"question {index}"))
                app.mount_transcript(AssistantMessage(f"answer {index}"))
                tool = make_tool_widget(f"read-{index}", "read_file")
                tool.set_arguments({"path": f"src/f{index}.py"})
                tool.set_result("ok")
                app.mount_transcript(ToolCallSummary([tool.snapshot()]))

            await pilot.pause()

            assert [message.message_text for message in app.query(UserMessage)] == [
                "question 0",
                "question 1",
                "question 2",
            ]
            assert [message.message_text for message in app.query(AssistantMessage)] == [
                "answer 0",
                "answer 1",
                "answer 2",
            ]
            assert len(list(app.query(ToolCallSummary))) == 3
            assert not list(app.query(".transcript-archive"))

    asyncio.run(_run())


def test_thinking_gradient_timer_pauses_when_hidden_or_idle(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    app = CodingAgentApp(workspace=tmp_path)

    async def _run() -> None:
        async with app.run_test() as pilot:
            await pilot.pause()
            assert app._presenter is not None
            app._presenter.handle("run_started", {"model_id": "openai:test"})
            app._presenter.handle("turn_started", {"turn": 0})
            app._presenter.handle(
                "model_retry_scheduled",
                {"turn": 0, "retry_after": 2.5, "attempt": 1},
            )
            await pilot.pause()

            thinking = app.query_one(ThinkingStatus)
            assert thinking._animation_timer is not None
            assert thinking._animation_timer._active.is_set()

            thinking.set_visible(False)
            await pilot.pause()
            assert not thinking._animation_timer._active.is_set()

            thinking.set_visible(True)
            await pilot.pause()
            assert thinking._animation_timer._active.is_set()

            thinking.set_text("Completed · idle")
            await pilot.pause()
            assert not thinking._working
            assert not thinking._animation_timer._active.is_set()

    asyncio.run(_run())


def test_churning_is_text_only_and_thinking_does_not_remount_when_last(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    app = CodingAgentApp(workspace=tmp_path)

    async def _run() -> None:
        async with app.run_test() as pilot:
            await pilot.pause()
            app.set_thinking("Thinking…")
            await pilot.pause()
            process = app.query_one(RunProcess)
            thinking = app.query_one(ThinkingStatus)
            assert process.timeline_items()[-1] is thinking

            thinking.set_churning()
            await pilot.pause()
            assert thinking.styles.opacity == 1.0
            assert any(
                verb in thinking.render().plain
                for verb in ThinkingStatus._CHURNING_VERBS
            )

            before = id(thinking)
            process.place_thinking_last()
            await pilot.pause()
            assert process.timeline_items()[-1] is thinking
            assert id(thinking) == before

    asyncio.run(_run())


@pytest.mark.parametrize(
    ("question", "tool_name", "title", "subject", "label"),
    [
        ("Overwrite existing file `src/app.py`? (1,234 bytes)", "write_file", " Overwrite existing file?  1,234 bytes", "src/app.py", "Write"),
        ("Apply a global patch to `src/app.py`?", "patch", " Apply a global patch?", "src/app.py", "Update"),
        ("Allow web search once?\n`textual option list`", "web_search", " Search the web?", "textual option list", "Web Search"),
        ("Allow mystery once?\n`x`", "mystery", " Allow mystery once?", "x", "Permission"),
    ],
)
def test_approval_card_titles_each_kind_of_request(
    question: str, tool_name: str, title: str, subject: str, label: str
) -> None:
    menu = SlashMenu(id="approval-menu")
    menu.set_question(question, ["Allow once", "Always allow", "Deny"], default="Allow once", kind="approval", tool_name=tool_name)
    assert str(menu.options[0].prompt) == title
    assert subject in str(menu.options[1].prompt)
    assert menu.border_title == label
    assert [menu._questions[i] for i in range(3)] == ["Allow once", "Always allow", "Deny"]
    assert menu.selected_value == "Allow once"


def test_ask_user_form_treats_a_blank_answer_as_unanswered() -> None:
    from coding_agent.tui.composer.form import QuestionForm

    form = QuestionForm([
        {"id": "what", "question": "What should it be called?"},
        {"id": "why", "question": "Why?", "options": [{"label": "Speed"}]},
    ])
    form.answers["what"] = ""
    assert not form.complete
    assert form.first_unanswered() == 0
    form.answers["what"] = "Chronometer"
    form.answers["why"] = "Speed"
    assert form.complete
