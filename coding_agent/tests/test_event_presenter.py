"""Unit tests for EventPresenter stream coalescing and chrome gating."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping, Optional

import pytest
from coding_agent.tui.chrome import cache_hit_percent
from coding_agent.tui.events import EventPresenter, UiRunState


class RecordingView:
    def __init__(self) -> None:
        self.assistant: list[tuple[str, bool]] = []
        self.finished_assistant = 0
        self.reasoning: list[tuple[str, bool]] = []
        self.finished_reasoning = 0
        self.tools: list[tuple[str, str]] = []
        self.artifacts: list[tuple[str, str, Path]] = []
        self.tool_updates: list[str] = []
        self.tool_output: list[tuple[str, str]] = []
        self.outcomes: list[tuple[str, Any]] = []
        self.streams: list[tuple[str, str]] = []
        self.tool_events: list[tuple[str, str, Any]] = []
        self.tool_payloads: list[tuple[str, Optional[Mapping[str, Any]], str]] = []
        self.notices: list[str] = []
        self.updates: list[tuple[str, bool]] = []
        self.hints: list[str] = []
        self.run_summaries: list[tuple[str, str, str]] = []
        self.thinking: list[str] = []
        self.working: list[str] = []
        self.finished_process: list[str] = []

    def set_assistant(self, text: str, *, new: bool = False) -> None:
        self.assistant.append((text, new))

    def finish_assistant(self) -> None:
        self.finished_assistant += 1

    def set_thinking(self, text: str) -> None:
        self.thinking.append(text)

    def set_working(self, detail: str = "") -> None:
        self.working.append(detail)

    def set_churning(self, turn: int = 0) -> None:
        del turn
        return None

    def set_reasoning(self, text: str, *, new: bool = False) -> None:
        self.reasoning.append((text, new))

    def finish_reasoning(self) -> None:
        self.finished_reasoning += 1

    def finish_process(
        self, title: str, *, collapse: bool = True, verb: str = "", duration: str = ""
    ) -> None:
        del collapse, verb, duration
        self.finished_process.append(title)

    def add_tool(self, call_id: str, name: str) -> None:
        self.tools.append((call_id, name))

    def update_tool(
        self,
        call_id: str,
        *,
        tool_name: str = "tool",
        arguments: Optional[Mapping[str, Any]] = None,
        raw_arguments: str = "",
        status: str = "preparing",
        result: Any = None,
        outcome: Any = None,
    ) -> None:
        del tool_name
        self.outcomes.append((call_id, outcome))
        self.tool_events.append((call_id, status, result))
        self.tool_updates.append(f"{call_id}:{status}")
        self.tool_payloads.append((call_id, arguments, raw_arguments))

    def append_tool_output(self, call_id: str, chunk: str, stream: str = "stdout") -> None:
        self.streams.append((call_id, stream))
        self.tool_output.append((call_id, chunk))
        self.tool_events.append((call_id, "output", chunk))

    def add_notice(self, text: str, tone: str = "info") -> None:
        del tone
        self.notices.append(text)

    def add_update(self, text: str, hint: str = "", *, sticky: bool = False) -> None:
        self.updates.append((text, sticky))
        self.hints.append(hint)

    def add_artifact(self, title: str, detail: str, path: Path) -> None:
        self.artifacts.append((title, detail, path))

    def remove_artifact(self, identifier: str) -> None:
        self.artifacts = [row for row in self.artifacts if row[2].parent.parent.name != identifier]

    def add_run_summary(
        self,
        summary: str,
        *,
        label: str = "summary so far",
        event_type: str = "run_summary",
    ) -> None:
        self.run_summaries.append((label, summary, event_type))


def _presenter(
    *,
    schedule: list | None = None,
    chrome: list[str] | None = None,
) -> tuple[EventPresenter, RecordingView, list[str]]:
    view = RecordingView()
    status_calls = chrome if chrome is not None else []
    kwargs: dict[str, Any] = dict(
        state=UiRunState(),
        view=view,
        set_status=status_calls.append,
        workspace="/tmp/ws",
    )
    if schedule is not None:
        kwargs["schedule_flush"] = schedule.append
    presenter = EventPresenter(**kwargs)
    return presenter, view, status_calls


def test_completed_metrics_use_run_usage_and_unique_call_counts() -> None:
    presenter, view, _ = _presenter()
    presenter.handle("run_started", {"ts": 100.0})
    for turn in range(44):
        presenter.handle("turn_started", {"turn": turn})
    presenter.handle("turn_started", {"turn": 43})
    for index in range(56):
        call = {"tool_call_id": str(index), "tool_name": "read_file"}
        presenter.handle("tool_call_started", call)
        presenter.handle("tool_call_delta", {**call, "delta": "{}"})
        presenter.handle("tool_execution_started", call)
    presenter.handle("tool_execution_started", call)
    presenter.handle("usage", {"prompt_tokens": 42030, "completion_tokens": 100})
    presenter.handle("run_completed", {
        "ts": 292.9,
        "usage": {"prompt_tokens": 1620916, "completion_tokens": 7031,
                  "reasoning_tokens": 2137, "total_tokens": 1627947},
        "context": {"tokens_used": 42030},
    })
    assert view.finished_process[-1] == (
        "3m 12s (↑1.62M ↓7.03k) · 44 model calls · 56 tool calls"
    )
    assert presenter.state.metrics.prompt_tokens == 1620916
    assert presenter.state.metrics.reasoning_tokens == 2137
    assert presenter.state.metrics.tokens_used == 42030


def test_completed_metrics_reset_and_use_monotonic_time_without_timestamps(monkeypatch) -> None:
    presenter, view, _ = _presenter()
    presenter.handle("run_started", {"ts": 100.0})
    presenter.handle("turn_started", {"turn": 0})
    presenter.handle("tool_execution_started", {"tool_call_id": "old"})
    presenter.handle("usage", {"prompt_tokens": 100, "estimated": True})
    presenter.handle("run_completed", {"ts": 105.0, "usage": {"prompt_tokens": 100}})
    assert "↑~100" in view.finished_process[-1]

    clock = iter([10.0, 15.9])
    monkeypatch.setattr("coding_agent.tui.events.time.monotonic", lambda: next(clock))
    presenter.handle("run_started", {})
    presenter.handle("turn_started", {"turn": 0})
    presenter.handle("model_retry_scheduled", {"attempt": 2, "retry_after": 1})
    presenter.handle("run_completed", {
        "usage": {"prompt_tokens": 1, "completion_tokens": 53, "total_tokens": 54},
    })
    assert view.finished_process[-1] == "5s (↑1 ↓53) · 1 model call · 0 tool calls"


def test_completed_output_is_replaced_before_process_is_finished() -> None:
    presenter, view, _ = _presenter()
    presenter.handle("run_started", {"ts": 100.0})
    presenter.handle("turn_started", {"turn": 0})
    presenter.handle("text_delta", {"delta": "intermediate"})
    presenter.handle(
        "run_completed",
        {
            "ts": 101.0,
            "output_text": "**final**\n\n- formatted",
            "usage": {"prompt_tokens": 4, "completion_tokens": 3, "total_tokens": 7},
        },
    )
    assert view.assistant[-1] == ("**final**\n\n- formatted", False)
    assert view.finished_assistant == 1
    assert view.finished_process[-1].endswith("1 model call · 0 tool calls")


def test_collected_events_are_ignored_by_the_presenter() -> None:
    presenter, view, _ = _presenter()
    presenter.handle("run_started", {"ts": 100.0})
    presenter.handle(
        "tool_call_started",
        {"tool_call_id": "read-1", "tool_name": "read_file", "collected": True},
    )
    presenter.handle("collected", {"run_id": "run", "seq": 3, "collected": True})
    presenter.handle("text_delta", {"delta": "final", "collected": True})
    presenter.handle("run_completed", {"ts": 101.0, "output_text": "final"})
    assert view.tools == []
    assert view.assistant[-1] == ("final", False)


def test_first_text_paints_immediately_and_later_deltas_coalesce() -> None:
    scheduled: list = []
    presenter, view, chrome = _presenter(schedule=scheduled)
    presenter.handle("run_started", {"model_id": "openai:test"})
    presenter.handle("turn_started", {"turn": 0})
    chrome.clear()
    view.assistant.clear()

    for index in range(20):
        presenter.handle("text_delta", {"delta": f"x{index}"})

    assert view.assistant == [("x0", True)]
    view.assistant.clear()
    assert len(scheduled) == 1
    assert len(chrome) == 1
    assert "phase=streaming" in chrome[0]

    scheduled[0]()
    assert len(view.assistant) == 1
    text, is_new = view.assistant[0]
    assert not is_new
    assert text.startswith("x0")
    assert text.endswith("x19")
    assert text.count("x") == 20

    presenter.handle("text_delta", {"delta": "y"})
    assert len(view.assistant) == 1
    assert len(scheduled) == 2
    scheduled[1]()
    assert len(view.assistant) == 2
    assert view.assistant[-1][0].endswith("y")
    assert view.assistant[-1][1] is False


def test_followup_starts_a_fresh_assistant_message() -> None:
    presenter, view, _ = _presenter(schedule=[])
    for answer in ("first", "second"):
        presenter.handle("run_started")
        presenter.handle("turn_started", {"turn": 0})
        presenter.handle("text_delta", {"delta": answer})
        assert view.assistant[-1] == (answer, True)
        presenter.handle("run_completed")
    assert view.finished_assistant == 2


def test_reasoning_deltas_coalesce_to_one_scheduled_paint() -> None:
    scheduled: list = []
    presenter, view, _chrome = _presenter(schedule=scheduled)
    presenter.handle("run_started", {"model_id": "openai:test"})
    presenter.handle("turn_started", {"turn": 0})
    view.reasoning.clear()

    presenter.handle(
        "reasoning_delta",
        {"delta": "Inspecting ", "text": "Inspecting ", "summary_index": 0},
    )
    presenter.handle(
        "reasoning_delta",
        {
            "delta": "the file.",
            "text": "Inspecting the file.",
            "summary_index": 0,
        },
    )
    assert view.reasoning == []
    assert view.finished_reasoning == 0
    assert len(scheduled) == 1

    scheduled[0]()
    assert view.reasoning == [("Inspecting the file.", True)]
    assert view.finished_reasoning == 0

    presenter.handle("text_delta", {"delta": "Done."})
    assert view.finished_reasoning == 1
    assert view.assistant == [("Done.", True)]
    assert len(scheduled) == 1


def test_gemini_thought_parts_stay_visible_when_index_repeats() -> None:
    scheduled: list = []
    presenter, view, _chrome = _presenter(schedule=scheduled)
    presenter.handle("run_started", {"model_id": "gemini:gemini-3.8-flash"})
    presenter.handle("turn_started", {"turn": 0})

    presenter.handle(
        "reasoning_delta",
        {"delta": "First thought.", "text": "First thought.", "summary_index": 0},
    )
    presenter.handle(
        "reasoning_delta",
        {"delta": "Second thought.", "text": "Second thought.", "summary_index": 0},
    )
    assert [text for text, _new in view.reasoning] == ["First thought."]
    assert view.finished_reasoning == 1

    scheduled[-1]()
    assert [text for text, _new in view.reasoning] == ["First thought.", "Second thought."]

    presenter.handle("tool_call_started", {"tool_call_id": "read-1", "tool_name": "read_file"})
    assert view.finished_reasoning == 2


def test_delta_only_reasoning_fragments_are_accumulated() -> None:
    scheduled: list = []
    presenter, view, _chrome = _presenter(schedule=scheduled)
    presenter.handle("run_started", {"model_id": "anthropic:test"})
    presenter.handle("turn_started", {"turn": 0})
    presenter.handle("reasoning_delta", {"delta": "Plan", "summary_index": 0})
    presenter.handle("reasoning_delta", {"delta": " the change", "summary_index": 0})

    scheduled[0]()

    assert view.reasoning == [("Plan the change", True)]


def test_partial_tool_argument_json_exposes_protocol_path() -> None:
    scheduled: list = []
    presenter, view, _chrome = _presenter(schedule=scheduled)
    presenter.handle(
        "tool_call_started",
        {"tool_call_id": "read-1", "tool_name": "read_file"},
    )
    presenter.handle(
        "tool_call_delta",
        {"tool_call_id": "read-1", "delta": '{"path":"history.py"'},
    )
    scheduled[0]()
    assert view.tool_payloads == [
        ("read-1", {"path": "history.py"}, '{"path":"history.py"')
    ]


def test_tool_argument_deltas_coalesce_to_one_scheduled_paint() -> None:
    scheduled: list = []
    presenter, view, _chrome = _presenter(schedule=scheduled)
    presenter.handle(
        "tool_call_started",
        {"tool_call_id": "read-1", "tool_name": "read_file"},
    )

    for delta in ('{"pa', 'th":"src/', 'app.py"}'):
        presenter.handle("tool_call_delta", {"tool_call_id": "read-1", "delta": delta})

    assert view.tool_updates == []
    assert len(scheduled) == 1

    scheduled[0]()
    assert view.tool_updates == ["read-1:preparing"]
    assert view.tool_payloads == [
        ("read-1", {"path": "src/app.py"}, '{"path":"src/app.py"}')
    ]


@pytest.mark.parametrize("prefix", [None, '{"command":"stale"}', '{"command":'])
def test_tool_argument_snapshots_replace_deltas_without_notices(prefix) -> None:
    scheduled: list = []
    presenter, view, _ = _presenter(schedule=scheduled)
    call = {"tool_call_id": "bash-1", "tool_name": "bash"}
    presenter.handle("tool_call_started", call)
    if prefix is not None:
        presenter.handle("tool_call_delta", {**call, "delta": prefix})
    raw = '{"command":"git diff --stat"}'
    for _ in range(2):
        presenter.handle("tool_call_arguments", {**call, "arguments": raw})
    assert view.notices == []
    assert view.tool_updates == []
    assert len(scheduled) == 1
    scheduled[0]()
    assert view.tool_payloads == [("bash-1", {"command": "git diff --stat"}, raw)]
    assert presenter.state.tool_args_preview == raw
    presenter.handle("tool_execution_started", {**call, "arguments": {"command": "git diff --stat"}})
    presenter.handle("tool_execution_completed", {**call, "status": "success", "result": "1 file changed"})
    assert view.tool_updates[-2:] == ["bash-1:running", "bash-1:done"]


def test_tool_start_flushes_buffered_assistant_before_add_tool() -> None:
    scheduled: list = []
    presenter, view, _chrome = _presenter(schedule=scheduled)
    presenter.handle("run_started", {"model_id": "openai:test"})
    presenter.handle("turn_started", {"turn": 0})
    for chunk in ("Hello ", "world"):
        presenter.handle("text_delta", {"delta": chunk})
    assert view.assistant == [("Hello ", True)]
    assert view.tools == []
    assert len(scheduled) == 1

    presenter.handle(
        "tool_call_started",
        {"tool_call_id": "read-1", "tool_name": "read_file"},
    )
    assert view.assistant == [("Hello ", True), ("Hello world", False)]
    assert view.tools == []
    assert view.finished_reasoning == 0

    scheduled[0]()
    assert view.assistant == [("Hello ", True), ("Hello world", False)]


def test_stream_deltas_paint_immediately_without_scheduler() -> None:
    presenter, view, _chrome = _presenter()
    presenter.handle("run_started", {"model_id": "openai:test"})
    presenter.handle("turn_started", {"turn": 0})
    presenter.handle("text_delta", {"delta": "Hello "})
    presenter.handle("text_delta", {"delta": "world"})
    assert view.assistant == [("Hello ", True), ("Hello world", False)]


def test_chrome_does_not_refresh_on_every_token() -> None:
    presenter, _view, chrome = _presenter()
    presenter.handle("run_started", {"model_id": "openai:test"})
    presenter.handle("turn_started", {"turn": 0})
    chrome.clear()

    presenter.handle("text_delta", {"delta": "a"})
    presenter.handle("text_delta", {"delta": "b"})
    presenter.handle("text_delta", {"delta": "c"})
    assert len(chrome) == 1

    presenter.handle(
        "usage",
        {
            "prompt_tokens": 12,
            "completion_tokens": 3,
            "total_tokens": 15,
            "cumulative_tokens": 15,
        },
    )
    assert len(chrome) == 2
    assert "tokens=15" in chrome[-1]


def test_run_summary_shows_summary_so_far() -> None:
    presenter, view, _chrome = _presenter()
    presenter.handle("run_started", {"model_id": "openai:test"})
    presenter.handle(
        "run_summary",
        {
            "label": "summary so far",
            "summary": "Patched the retry helper.\nAdded after-run learning recap.",
        },
    )
    assert view.notices == []
    assert view.run_summaries == [
        (
            "summary so far",
            "Patched the retry helper.\nAdded after-run learning recap.",
            "run_summary",
        )
    ]


def test_compaction_completed_updates_context_metrics_and_repaints_chrome() -> None:
    presenter, view, chrome = _presenter()
    presenter.handle("run_started", {"model_id": "openai:test"})
    presenter.handle(
        "context",
        {
            "turn": 0,
            "context_limit": 100_000,
            "tokens_used": 90_000,
            "context_left": 10_000,
            "utilization": 0.9,
        },
    )
    chrome.clear()

    presenter.handle("compaction_started", {"turn": 1, "message_count": 30, "manual": True})
    assert view.updates[-1] == ("Starting compaction · 30 messages", True)
    presenter.handle(
        "compaction_completed",
        {
            "turn": 1,
            "message_count_before": 30,
            "message_count_after": 12,
            "estimated_tokens_before": 90_000,
            "estimated_tokens_after": 25_000,
            "context_limit": 100_000,
            "manual": True,
        },
    )

    metrics = presenter.state.metrics
    assert metrics.tokens_used == 25_000
    assert metrics.context_left == 75_000
    assert metrics.context_limit == 100_000
    assert metrics.utilization == 0.25
    assert presenter.state.detail == "ready"
    assert chrome and "tokens=25000" in chrome[-1]
    assert "context_left=75000/100000" in chrome[-1]
    assert view.updates[-1] == (
        "Compacted · 30 → 12 messages · ~90,000 → ~25,000 tokens",
        False,
    )


def test_compaction_completed_without_estimate_keeps_metrics() -> None:
    presenter, view, _chrome = _presenter()
    presenter.handle("run_started", {"model_id": "openai:test"})
    presenter.handle("context", {"context_limit": 1_000, "tokens_used": 400, "context_left": 600})

    presenter.handle(
        "compaction_completed",
        {"message_count_before": 9, "message_count_after": 4},
    )

    assert presenter.state.metrics.tokens_used == 400
    assert presenter.state.metrics.context_left == 600
    assert view.updates[-1] == ("Compacted · 9 → 4 messages", False)


def test_tool_output_burst_preserves_stream_order() -> None:
    scheduled: list = []
    presenter, view, _ = _presenter(schedule=scheduled)
    for stream, chunk in [("stdout", "a"), ("stdout", "b"), ("stderr", "c"), ("stdout", "d")]:
        presenter.handle("tool_execution_output", {"tool_call_id": "bash", "stream": stream, "delta": chunk})
    assert len(scheduled) == 1
    scheduled[0]()
    assert view.tool_output == [("bash", "ab"), ("bash", "c"), ("bash", "d")]
    assert view.streams == [("bash", "stdout"), ("bash", "stderr"), ("bash", "stdout")]


def test_context_only_schedules_footer_paint() -> None:
    scheduled: list = []
    presenter, _view, chrome = _presenter(schedule=scheduled)
    presenter.handle("run_started")
    chrome.clear()
    presenter.handle("context", {"tokens_used": 42, "context_limit": 100})
    assert chrome == []
    assert len(scheduled) == 1
    scheduled[0]()
    assert len(chrome) == 1
    assert presenter.state.metrics.tokens_used == 42


def test_usage_events_repaint_footer_with_session_cache_rate() -> None:
    scheduled: list = []
    presenter, _view, chrome = _presenter(schedule=scheduled)
    presenter.handle("run_started")
    chrome.clear()
    presenter.handle("usage", {"prompt_tokens": 10_000, "cache_read_tokens": 0, "cache_write_tokens": 8_000})
    scheduled.pop()()
    presenter.handle("usage", {"prompt_tokens": 10_500, "cache_read_tokens": 8_000, "cache_write_tokens": 2_000})
    scheduled.pop()()
    assert len(chrome) == 2
    assert cache_hit_percent(presenter.state.metrics) == 76
    presenter.handle("run_completed", {"usage": {"prompt_tokens": 20_500, "cache_read_tokens": 8_000}})
    assert cache_hit_percent(presenter.state.metrics) == 76


def test_cache_usage_identifies_model_when_not_yet_selected() -> None:
    presenter, _view, _chrome = _presenter()
    presenter.handle("run_started")
    presenter.handle("usage", {"model_id": "anthropic:claude", "prompt_tokens": 100, "cache_read_tokens": 75})
    assert presenter.state.model_id == "anthropic:claude"
    assert cache_hit_percent(presenter.state.metrics) == 75
    presenter.handle("usage", {"model_id": "openai:gpt", "prompt_tokens": 100, "cache_read_tokens": 0})
    assert cache_hit_percent(presenter.state.metrics) == 75
    presenter.state.set_model("openai:gpt")
    assert cache_hit_percent(presenter.state.metrics) is None


def test_usage_burst_coalesces_footer_repaints() -> None:
    scheduled: list = []
    presenter, _view, chrome = _presenter(schedule=scheduled)
    presenter.handle("run_started")
    chrome.clear()
    for count in range(100):
        presenter.handle("usage", {"prompt_tokens": 10, "completion_tokens": count})
    assert chrome == []
    assert len(scheduled) == 1
    scheduled[0]()
    assert len(chrome) == 1
    assert presenter.state.metrics.completion_tokens == 99


@pytest.mark.parametrize("stream", ["text", "reasoning"])
def test_observations_share_one_tick_with_stream_paints(stream: str) -> None:
    scheduled: list = []
    presenter, view, _ = _presenter(schedule=scheduled)
    presenter.handle("run_started")
    view.thinking.clear()
    for index, chunk in enumerate(("first ", "second", " third"), 1):
        presenter.handle(f"{stream}_delta", {"delta": chunk})
        presenter.handle("usage", {"prompt_tokens": 10, "completion_tokens": index})
        presenter.handle("context", {"tokens_used": index, "context_limit": 100})
        presenter.handle("tool_execution_output", {"tool_call_id": "a", "delta": chunk})
        presenter.handle("tool_execution_output", {"tool_call_id": "b", "delta": str(index)})
    assert presenter.state.metrics.completion_tokens == 3
    assert presenter.state.metrics.tokens_used == 3
    assert view.assistant == ([("first ", True)] if stream == "text" else [])
    assert view.reasoning == view.tool_output == view.thinking == []
    assert len(scheduled) == 1

    scheduled[0]()
    paints = view.assistant if stream == "text" else view.reasoning
    assert paints == ([("first ", True), ("first second third", False)] if stream == "text"
                      else [("first second third", True)])
    assert view.tool_output == [("a", "first second third"), ("b", "123")]
    assert view.thinking == ["Thinking · 10 in / 3 out"]


@pytest.mark.parametrize("status", ["success", "error", "cancelled", "timeout"])
def test_tool_completion_flushes_output_before_result(status: str) -> None:
    scheduled: list = []
    presenter, view, _ = _presenter(schedule=scheduled)
    for chunk in ("one\n", "two\n"):
        presenter.handle("tool_execution_output", {"tool_call_id": "bash", "delta": chunk})
    assert len(scheduled) == 1
    assert view.tool_output == []
    presenter.handle("tool_execution_completed", {
        "tool_call_id": "bash", "status": status, "result": "final",
    })
    final_status = "done" if status == "success" else "failed"
    assert view.tool_events == [
        ("bash", "output", "one\ntwo\n"), ("bash", final_status, "final"),
    ]
    scheduled[0]()
    assert len(view.tool_events) == 2


def test_interrupted_response_notice_says_it_may_be_incomplete() -> None:
    presenter, view, _ = _presenter()
    presenter.handle("text_delta", {"delta": "partial"})
    presenter.handle("response_interrupted", {
        "reason": "connection",
        "message": "The connection dropped mid-response. The response above may be incomplete.",
    })
    assert view.finished_assistant == 1
    assert view.notices == [
        ":: The connection dropped mid-response. The response above may be incomplete."
    ]
    assert view.updates[0][0].endswith("may be incomplete.")
    assert view.hints == ["continue ?"]


def test_failures_and_cancel_use_the_composer_banner() -> None:
    presenter, view, _ = _presenter()
    presenter.handle("run_failed", {"message": "ssl/tls alert bad record mac"})
    presenter.handle("run_cancelled", {"reason": "user_cancel"})
    presenter.handle("run_limit_exceeded", {"limit": "max_turns"})
    titles = [title for title, _sticky in view.updates]
    assert view.notices == []
    assert titles[0].startswith("SSL connection failed")
    assert "User cancel" in titles
    assert any("max_turns" in title for title in titles)
    assert all(sticky is False for _title, sticky in view.updates)


@pytest.mark.parametrize("event", ["run_completed", "run_failed", "run_cancelled", "run_limit_exceeded", "turn_completed"])
def test_structural_end_events_drain_observational_paints(event: str) -> None:
    scheduled: list = []
    presenter, view, _ = _presenter(schedule=scheduled)
    presenter.handle("text_delta", {"delta": "answer"})
    presenter.handle("usage", {"prompt_tokens": 5})
    presenter.handle("tool_execution_output", {"delta": "output"})
    presenter.handle(event)
    assert view.assistant == [("answer", True)]
    assert view.tool_output == [("tool", "output")]
    assert "Thinking · 5 in / 0 out" in view.thinking
    before = list(view.thinking)
    scheduled[0]()
    assert view.thinking == before
    assert len(view.tool_output) == 1


def test_run_start_discards_pending_paints_and_invalidates_old_tick() -> None:
    scheduled: list = []
    presenter, view, _ = _presenter(schedule=scheduled)
    presenter.handle("text_delta", {"delta": "old"})
    presenter.handle("usage", {"prompt_tokens": 999})
    presenter.handle("tool_execution_output", {"delta": "old output"})
    presenter.handle("run_started")
    presenter.handle("text_delta", {"delta": "new"})
    presenter.handle("usage", {"prompt_tokens": 1})
    presenter.handle("tool_execution_output", {"delta": "new output"})
    assert len(scheduled) == 2
    scheduled[0]()
    assert view.assistant == [("old", True), ("new", True)]
    assert view.tool_output == []
    assert view.thinking == ["Thinking…"]
    scheduled[1]()
    assert view.assistant == [("old", True), ("new", True)]
    assert view.tool_output == [("tool", "new output")]
    assert view.thinking == ["Thinking…", "Thinking · 1 in / 0 out"]


def test_observations_paint_synchronously_without_scheduler() -> None:
    presenter, view, _ = _presenter()
    for index in (1, 2):
        presenter.handle("usage", {"prompt_tokens": index})
        presenter.handle("tool_execution_output", {"delta": str(index)})
    assert view.thinking == ["Thinking · 1 in / 0 out", "Thinking · 2 in / 0 out"]
    assert view.tool_output == [("tool", "1"), ("tool", "2")]


def test_stale_structural_flush_tick_does_not_drain_next_interval() -> None:
    scheduled: list = []
    presenter, view, _ = _presenter(schedule=scheduled)
    presenter.handle("tool_execution_output", {"delta": "first"})
    presenter.handle("context_warning")
    presenter.handle("tool_execution_output", {"delta": "second"})
    assert len(scheduled) == 2
    scheduled[0]()
    assert view.tool_output == [("tool", "first")]
    scheduled[1]()
    assert view.tool_output == [("tool", "first"), ("tool", "second")]


def test_artifact_events_add_an_artifact_row() -> None:
    presenter, view, _ = _presenter()
    manifest = {"kind": "csv", "version": 1, "title": "data.csv", "path": "/tmp/a/v1/data.csv"}
    presenter.handle("artifact_created", manifest)
    presenter.handle("artifact_updated", {**manifest, "version": 2, "path": "/tmp/a/v2/data.csv"})
    presenter.handle("artifact_created", {"title": "no path"})
    assert view.artifacts == [
        ("data.csv", "csv · v1", Path("/tmp/a/v1/data.csv")),
        ("data.csv", "csv · v2 · updated", Path("/tmp/a/v2/data.csv")),
    ]
    presenter.handle("artifact_deleted", {"id": "a"})
    assert view.artifacts == []
    assert "Artifact deleted · a" in view.notices


@pytest.mark.parametrize(
    ("payload", "text"),
    [
        ({"kind": "approval", "tool": "bash", "decision": "allow", "rule": "unattended"},
         "auto-approved bash · unattended"),
        ({"kind": "approval", "tool": "bash", "decision": "deny", "rule": "rm -rf *"},
         "auto-denied bash · rule rm -rf *"),
        ({"kind": "ask_user", "question": "Which color?"}, "auto-skipped question · unattended · Which color?"),
        ({"kind": "approval", "tool": "patch"}, "auto decision · patch"),
        ({}, "auto decision · tool"),
    ],
)
def test_auto_decision_is_one_typed_line(payload: dict[str, Any], text: str) -> None:
    presenter, view, _ = _presenter()
    presenter.handle("auto_decision", {**payload, "run_id": "r", "session_id": "s", "seq": 3})
    assert view.notices == [text]
    assert "{" not in view.notices[0]


def test_performance_report_is_scoped_to_the_latest_run_and_session() -> None:
    presenter, _, _ = _presenter()
    presenter.handle("run_started", {"session_id": "first"})
    presenter.handle("usage", {"cache_read_tokens": 200, "cache_write_tokens": 10})
    presenter.handle("turn_completed", {"duration_ms": 80, "first_output_ms": 20})
    presenter.handle("turn_completed", {"duration_ms": 120, "first_output_ms": 40})
    presenter.handle("run_completed", {"duration_ms": 240})
    report = presenter.performance.report("first")
    assert "First model output · 2 samples · avg 30 ms · max 40 ms" in report
    assert "Model turn · 2 samples · avg 100 ms · max 120 ms" in report
    assert "200 read · 10 written" in report
    assert "No latency samples" in presenter.performance.report("other")
    presenter.handle("run_started", {"session_id": "first"})
    assert "No latency samples" in presenter.performance.report("first")


def test_performance_report_marks_missing_cache_usage() -> None:
    presenter, _, _ = _presenter()
    presenter.handle("run_started", {"session_id": "first"})
    presenter.handle("usage", {"cache_read_tokens": 12, "cache_write_tokens": None})
    presenter.handle("usage", {"cache_read_tokens": None, "cache_write_tokens": None})
    presenter.handle("turn_completed", {"duration_ms": 10})
    assert "12+ read · unknown written" in presenter.performance.report("first")


def test_config_changed_shows_a_short_notice_not_the_raw_payload() -> None:
    presenter, view, _ = _presenter()
    presenter.handle("config_changed", {"approvals": {"mode": "always_allow"}, "run_id": "r", "seq": 22})
    presenter.handle("config_changed", {"addons": "Reloaded 2 addons"})
    assert view.notices == ["Approvals · always allow", "Reloaded 2 addons"]


def test_turn_recap_only_for_latest_completed_run_and_never_twice() -> None:
    presenter, view, _ = _presenter()
    first = {"run_id": "one", "kind": "turn_recap", "label": "Turn recap", "summary": "Done."}
    presenter.handle("run_started", {"run_id": "one"})
    presenter.handle("run_summary", first)
    assert not view.run_summaries
    presenter.handle("run_completed", {"run_id": "one", "output_text": "Answer"})
    presenter.handle("run_summary", first)
    presenter.handle("run_summary", first)
    presenter.handle("run_started", {"run_id": "two"})
    presenter.handle("run_summary", first)
    presenter.handle("run_completed", {"run_id": "two", "output_text": "Next answer"})
    presenter.handle("run_summary", first)
    presenter.handle("run_summary", {**first, "run_id": "two", "summary": "Next done."})
    assert view.run_summaries == [
        ("Turn recap", "Done.", "turn_recap"), ("Turn recap", "Next done.", "turn_recap"),
    ]


def test_fallback_model_is_announced_without_a_retry_countdown() -> None:
    presenter, view, _ = _presenter()
    presenter.handle("run_started", {"ts": 100.0})
    presenter.handle("turn_started", {"turn": 0})

    presenter.handle("model_retry_scheduled", {
        "reason": "fallback_model", "retry_after": 0.0, "attempt": 1,
        "message": "The model is unavailable; continuing this run with b:two.",
    })

    assert presenter.state.detail == "using fallback model"
    assert view.notices == ["The model is unavailable; continuing this run with b:two."]
    assert view.working[-1] == "Continuing with the fallback model"
