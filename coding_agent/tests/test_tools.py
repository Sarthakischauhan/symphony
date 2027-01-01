"""Tests for the intentionally small coding-agent tool surface."""

from __future__ import annotations

import asyncio
import base64
import inspect
import json
import time
from pathlib import Path

import pytest
from coding_agent.config.config import ApprovalConfig, ReadFileConfig
from coding_agent.tools.ask_user import AskUserFailed, AskUserTool
from coding_agent.tools.bash import BashTool, CommandFailed, CommandTimedOut
from coding_agent.tools.generate_image import GenerateImageTool
from coding_agent.tools.patch import PatchTool
from coding_agent.tools.read_file import ReadFileTool
from coding_agent.tools.search import SearchTool
from coding_agent.tools.toolset import build_tools
from coding_agent.tools.write_file import WriteFileArgs, WriteFileTool
from coding_agent.tui.sink import TextualEventSink
from coding_agent.tui.widgets.call import ToolCallWidget
from coding_agent.tui.widgets.image import GenerateImageWidget
from coding_agent.tui.widgets.read import ReadFileWidget

PNG_1X1 = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)
GIF_1X1 = (
    b"GIF89a\x01\x00\x01\x00\x80\x00\x00\xff\xff\xff\x00\x00\x00"
    b"!\xf9\x04\x01\x00\x00\x00\x00,\x00\x00\x00\x00\x01\x00\x01\x00\x00"
    b"\x02\x02D\x01\x00;"
)


def test_tool_surface_is_small(tmp_path: Path) -> None:
    assert [tool.name for tool in build_tools(tmp_path)] == [
        "read_file", "write_file", "create_artifact", "patch", "bash",
        "search", "web_search", "ask_user", "codemode",
    ]


def test_image_generation_is_not_exposed(tmp_path: Path) -> None:
    from coding_agent.config.config import ToolsConfig

    import coding_agent

    assert "GenerateImageTool" not in coding_agent.__all__
    assert "GenerateImageArgs" not in coding_agent.__all__
    for learning_enabled in (False, True):
        for web_search_enabled in (False, True):
            config = ToolsConfig()
            config.web_search.enabled = web_search_enabled
            names = {tool.name for tool in build_tools(tmp_path, config=config, learning_enabled=learning_enabled)}
            assert "generate_image" not in names
            assert "save_artifact" not in names


def test_read_file_returns_image_parts_by_type(tmp_path: Path) -> None:
    png = tmp_path / "shot.png"
    png.write_bytes(PNG_1X1)
    gif = tmp_path / "anim.gif"
    gif.write_bytes(GIF_1X1)
    nameless = tmp_path / "screenshot"
    nameless.write_bytes(PNG_1X1)
    notes = tmp_path / "notes.py"
    notes.write_text("print(1)\n", encoding="utf-8")
    blob = tmp_path / "data.bin"
    blob.write_bytes(b"\xff\xfe\x00\x00not-an-image")

    tool = ReadFileTool(tmp_path)
    png_result = tool.run("shot.png")
    assert isinstance(png_result, list)
    assert png_result[0]["text"].startswith("Read image shot.png")
    assert png_result[1]["type"] == "image"
    assert png_result[1]["media_type"] == "image/png"
    assert png_result[1]["filename"] == "shot.png"

    gif_result = tool.run("anim.gif")
    assert gif_result[1]["media_type"] == "image/gif"

    sniffed = tool.run("screenshot")
    assert sniffed[1]["media_type"] == "image/png"

    assert tool.run("notes.py") == "   1|print(1)\n"
    assert tool.run("data.bin").startswith("error: file is not valid UTF-8 text")

    wrapped = tool.as_harness_tool()
    executed = asyncio.run(wrapped.execute(sink=None, args={"path": "shot.png", "activity": {"verb": "Reading", "reason": "See the image"}}))
    assert isinstance(executed, list)
    assert executed[1]["type"] == "image"


def test_read_file_rejects_oversized_images(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    image = tmp_path / "huge.png"
    image.write_bytes(PNG_1X1)
    config = ReadFileConfig(max_image_bytes=1)
    result = ReadFileTool(tmp_path, config=config).run("huge.png")
    assert result.startswith("error: image exceeds")


def test_read_file_widget_summarizes_image_results() -> None:
    widget = ReadFileWidget("read-1", "read_file")
    widget.result = "Read image shot.gif (image/gif, 1,204 bytes)\n[image:shot.gif]"
    assert widget._result_summary() == "Read image shot.gif (image/gif, 1,204 bytes)"


def test_write_file_preserves_whitespace_through_validation(tmp_path: Path) -> None:
    args = WriteFileArgs.model_validate({"path": "  a.py  ", "content": "    x = 1\n\n"})
    assert args.path == "a.py"
    assert args.content == "    x = 1\n\n"
    tool = WriteFileTool(tmp_path).as_harness_tool()
    result = asyncio.run(tool.execute(sink=None, args={**args.model_dump(), "activity": {"verb": "Writing", "reason": "Create the file"}}))
    assert result.startswith("wrote a.py")
    assert (tmp_path / "a.py").read_text(encoding="utf-8") == "    x = 1\n\n"


def test_generate_image_writes_file_and_returns_image_parts(tmp_path: Path) -> None:
    async def fake_generate(prompt: str, output_format: str) -> tuple[bytes, str]:
        assert prompt == "a red square"
        assert output_format == "png"
        return PNG_1X1, "image/png"

    tool = GenerateImageTool(tmp_path, generate=fake_generate)
    result = asyncio.run(tool.run("a red square", "assets/icon.png"))
    assert isinstance(result, list)
    assert result[0]["text"].startswith("Wrote image assets/icon.png")
    assert result[1]["type"] == "image"
    assert result[1]["media_type"] == "image/png"
    assert result[1]["filename"] == "icon.png"
    written = tmp_path / "assets" / "icon.png"
    assert written.read_bytes() == PNG_1X1

    wrapped = tool.as_harness_tool()
    executed = asyncio.run(
        wrapped.execute(
            sink=None,
            args={"prompt": "a red square", "path": "assets/icon.png", "activity": {"verb": "Drawing", "reason": "Make the icon"}},
        )
    )
    assert isinstance(executed, list)
    assert executed[1]["type"] == "image"


def test_generate_image_rejects_non_image_paths_and_missing_provider(tmp_path: Path) -> None:
    async def fake_generate(prompt: str, output_format: str) -> tuple[bytes, str]:
        del prompt, output_format
        return PNG_1X1, "image/png"

    tool = GenerateImageTool(tmp_path, generate=fake_generate)
    assert "path must end in" in asyncio.run(tool.run("a cat", "notes.txt"))
    outside = tmp_path / "elsewhere" / "out.png"
    written = asyncio.run(tool.run("a cat", str(outside)))
    assert isinstance(written, list)
    assert "Wrote image" in written[0]["text"]
    assert outside.is_file()

    class EmptyRegistry:
        async def generate_image(self, prompt: str, **kwargs: object) -> tuple[bytes, str]:
            del prompt, kwargs
            raise RuntimeError("image generation requires an OpenAI or Gemini provider")

    missing = GenerateImageTool(tmp_path, registry=EmptyRegistry())
    error = asyncio.run(missing.run("a cat", "cat.png"))
    assert error.startswith("error: image generation failed")
    assert "OpenAI or Gemini" in error
    assert not (tmp_path / "cat.png").exists()


def test_generate_image_widget_summarizes_and_opens_preview(tmp_path: Path) -> None:


    (tmp_path / "icon.png").write_bytes(PNG_1X1)
    widget = GenerateImageWidget("img-1", "generate_image")
    widget.set_arguments({"path": "icon.png", "prompt": "a red square"})
    widget.set_result("Wrote image icon.png (image/png, 70 bytes)\n[image:icon.png]")
    assert widget._summary() == "icon.png"
    assert widget._result_summary() == "Wrote image icon.png (image/png, 70 bytes)"
    rows = widget._body_rows()
    chip = rows[-1]
    assert "[Image 1]" in chip.plain


def test_generate_image_overwrite_asks_for_approval(tmp_path: Path) -> None:
    from coding_agent.addons.approvals import ApprovalPolicy

    (tmp_path / "icon.png").write_bytes(PNG_1X1)
    approvals = ApprovalConfig()
    policy = ApprovalPolicy(tmp_path)
    prompt = policy.prompt_for(
        approvals, "generate_image", {"path": "icon.png", "prompt": "a cat"}
    )
    assert "Overwrite" in prompt
    fresh = policy.prompt_for(
        approvals, "generate_image", {"path": "new.png", "prompt": "a cat"}
    )
    assert fresh == ""


def test_search_content_literal_regex_and_glob(tmp_path: Path) -> None:
    (tmp_path / "a.py").write_text("def alpha():\n    return 1\n", encoding="utf-8")
    (tmp_path / "b.txt").write_text("alpha text\n", encoding="utf-8")
    search = SearchTool(tmp_path)
    literal = search.run(query="alpha", glob="*.py")
    assert "a.py:1:def alpha():" in literal
    assert "b.txt" not in literal
    regex = search.run(query=r"return\s+\d", regex=True)
    assert "a.py:2:" in regex


def test_search_file_names(tmp_path: Path) -> None:
    (tmp_path / "agent.py").write_text("", encoding="utf-8")
    (tmp_path / "notes.txt").write_text("", encoding="utf-8")
    result = SearchTool(tmp_path).run(query="agent", mode="files")
    assert "agent.py" in result
    assert "notes.txt" not in result


def test_search_skips_ignored_dirs_and_sniffs_a_prefix(tmp_path: Path, monkeypatch) -> None:
    (tmp_path / "keep.py").write_text("needle\n", encoding="utf-8")
    skipped = tmp_path / "node_modules"
    skipped.mkdir()
    (skipped / "dep.py").write_text("needle\n", encoding="utf-8")
    binary = tmp_path / "blob.bin"
    binary.write_bytes(b"\x00needle" + b"x" * 8)

    opened: list[int] = []
    original_open = Path.open

    def tracking_open(self, *args, **kwargs):  # type: ignore[no-untyped-def]
        handle = original_open(self, *args, **kwargs)
        if self == binary and "b" in str(args[0] if args else kwargs.get("mode", "r")):
            inner_read = handle.read

            def limited_read(size: int = -1) -> bytes:
                opened.append(size)
                return inner_read(size)

            handle.read = limited_read  # type: ignore[method-assign]
        return handle

    monkeypatch.setattr("coding_agent.tools.search.find_rg", lambda: None)
    monkeypatch.setattr(Path, "open", tracking_open)
    result = SearchTool(tmp_path).run(query="needle")
    assert "keep.py:1:needle" in result
    assert "node_modules" not in result
    assert "blob.bin" not in result
    assert opened and opened[0] > 0


def test_search_outside_working_dir_and_bad_regex(tmp_path: Path) -> None:
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    (outside / "hit.txt").write_text("needle\n", encoding="utf-8")
    search = SearchTool(cwd)
    result = search.run(query="needle", path=str(outside))
    assert "hit.txt" in result
    assert search.run(query="[", regex=True).startswith("error: invalid regex")


def test_patch_keeps_unique_match_contract(tmp_path: Path) -> None:
    path = tmp_path / "a.txt"
    path.write_text("x\nx\n", encoding="utf-8")
    patch = PatchTool(tmp_path)
    assert "matched 2 times" in patch.run("a.txt", "x", "y")
    assert patch.run("a.txt", "x", "y", replace_all=True).startswith("patched")
    assert path.read_text(encoding="utf-8") == "y\ny\n"


def test_tools_read_and_write_outside_working_directory(tmp_path: Path) -> None:
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    outside = tmp_path / "elsewhere" / "note.txt"
    outside.parent.mkdir()
    outside.write_text("hello\n", encoding="utf-8")
    read = ReadFileTool(cwd)
    assert "hello" in read.run(str(outside))
    writer = WriteFileTool(cwd)
    assert writer.run("../elsewhere/note.txt", "bye\n").startswith("wrote")
    assert outside.read_text(encoding="utf-8") == "bye\n"


def test_bash_is_async_and_does_not_use_blocking_run() -> None:
    source = inspect.getsource(BashTool)
    assert "subprocess.run" not in source
    assert inspect.iscoroutinefunction(BashTool.run)


def test_a_tool_call_without_verb_and_reason_is_rejected(tmp_path: Path) -> None:
    tool = BashTool(tmp_path).as_harness_tool()
    schema = tool.parameters
    assert "activity" in schema["required"]
    assert schema["properties"]["activity"]["required"] == ["verb", "reason"]

    from core_harness.tool_runner import _require_activity

    from core_harness import ToolCall

    def call(arguments: dict) -> str | None:
        return _require_activity(ToolCall(id="c", name="bash", arguments=arguments), tool)

    assert call({"command": "printf nope"}) == "bash requires activity.verb and activity.reason"
    assert call({"command": "printf nope", "activity": {"verb": "Running"}}) == "bash requires activity.reason"
    assert call({"command": "printf ok", "activity": {"verb": "Running", "reason": "Verify"}}) is None


def test_workspace_tools_accept_ui_activity_without_passing_it_to_run(
    tmp_path: Path,
) -> None:
    tool = BashTool(tmp_path).as_harness_tool()
    activity = {
        "verb": "Running",
        "reason": "Verify the change",
        "group": "validation",
    }

    schema = tool.parameters
    assert schema["properties"]["activity"]["properties"]["reason"]["type"] == "string"
    assert "nested object" in schema["properties"]["activity"]["description"]

    result = asyncio.run(
        tool.execute(
            sink=None,
            args={
                "command": "printf activity-ok",
                "activity": activity,
            },
        )
    )
    assert result == "activity-ok"


def test_configured_tools_also_strip_ui_activity(tmp_path: Path) -> None:
    search = SearchTool(tmp_path)
    prepared = search.prepare_args(
        {
            "query": "needle",
            "activity": {
                "verb": "Searching",
                "reason": "Find the code",
                "group": "inspection",
            },
        }
    )
    assert "activity" not in prepared
    assert prepared["max_results"] == search.config.default_max_results


def test_workspace_tools_strip_flattened_activity_aliases(tmp_path: Path) -> None:
    search = SearchTool(tmp_path)
    prepared = search.prepare_args(
        {
            "query": "needle",
            "verb": "Searching",
            "goal": "Find the code",
            "group": "inspection",
            "activity": {"verb": "Searching", "reason": "Find the code"},
        }
    )
    assert prepared == {
        "query": "needle",
        "max_results": search.config.default_max_results,
        "max_line_chars": search.config.default_max_line_chars,
    }

    result = asyncio.run(
        search.execute(
            sink=None,
            args={
                "query": "needle",
                "activity": {"verb": "Searching", "reason": "Find the code"},
            },
        )
    )
    assert "no content matches" in result or "matches" in result


@pytest.mark.slow
def test_bash_caps_and_times_out_without_blocking(tmp_path: Path) -> None:
    tool = BashTool(tmp_path).as_harness_tool()

    async def _run() -> None:
        capped = await tool.execute(
            sink=None,
            args={"command": "python3 -c \"print('x' * 80_000)\"", "activity": {"verb": "Running", "reason": "Check the cap"}},
        )
        assert "truncated" in capped
        assert len(capped.encode("utf-8")) < tool.config.max_output_bytes + 200

        started = time.monotonic()
        with pytest.raises(CommandTimedOut, match="timed out after 1s\nHELLO_BEFORE_SLEEP"):
            await tool.execute(
                sink=None,
                args={
                    "command": (
                        "python3 -c \"import sys,time; print('HELLO_BEFORE_SLEEP', "
                        "flush=True); time.sleep(30)\""
                    ),
                    "timeout": 1,
                    "activity": {"verb": "Running", "reason": "Check the timeout"},
                },
            )
        assert time.monotonic() - started < 5

        with pytest.raises(CommandFailed) as failed:
            await tool.execute(
                sink=None,
                args={"command": "python3 -c \"import sys; sys.exit(7)\"", "activity": {"verb": "Running", "reason": "Check the exit"}},
            )
        assert failed.value.exit_code == 7
        assert str(failed.value).startswith("exit=7")

        tail = await tool.execute(
            sink=None,
            args={
                "command": (
                    "python3 -c \"print('HEAD_MARKER'); print('y' * 80_000); "
                    "print('TAIL_MARKER')\""
                ),
                "activity": {"verb": "Running", "reason": "Check the tail"},
            },
        )
        assert "TAIL_MARKER" in tail
        assert "truncated" in tail

    asyncio.run(_run())


def test_bash_cancel_kills_process_group(tmp_path: Path) -> None:
    tool = BashTool(tmp_path).as_harness_tool()

    async def _run() -> None:
        task = asyncio.create_task(
            tool.execute(
                sink=None,
                args={"command": "sleep 30", "timeout": 30, "activity": {"verb": "Running", "reason": "Check cancel"}},
            )
        )
        await asyncio.sleep(0.15)
        task.cancel()
        started = time.monotonic()
        try:
            await task
        except asyncio.CancelledError:
            pass
        assert time.monotonic() - started < 2

    asyncio.run(_run())


def test_control_plane_approval_policy_and_always_allow(tmp_path: Path) -> None:
    from coding_agent.addons.approvals import ApprovalAddon, ApprovalPolicy

    (tmp_path / "existing.txt").write_text("old", encoding="utf-8")
    plane = TextualEventSink(workspace=tmp_path)
    approvals = ApprovalConfig()
    policy = ApprovalPolicy(tmp_path)
    prompt = policy.prompt_for(approvals, "bash", {"command": "ls"})
    assert "ls" in prompt
    overwrite_prompt = policy.prompt_for(
        approvals, "write_file", {"path": "existing.txt"}
    )
    assert "Overwrite" in overwrite_prompt
    broad = policy.prompt_for(
        approvals,
        "patch",
        {"path": "existing.txt", "old_str": "x" * 500, "new_str": "y", "replace_all": False},
    )
    assert broad
    surgical = policy.prompt_for(
        approvals,
        "patch",
        {"path": "existing.txt", "old_str": "old", "new_str": "new", "replace_all": False},
    )
    assert not surgical
    addon = ApprovalAddon(tmp_path, plane, approvals=approvals)
    asyncio.run(addon.set_mode("always_allow"))
    assert asyncio.run(addon.before_tool(tool_name="bash", arguments={"command": "echo hi"})) is None


def test_tool_widget_only_treats_error_prefix_as_failed() -> None:
    widget = ToolCallWidget("call-1", "bash")
    widget.set_result("exit=1\nFAILED tests/test_foo.py")
    assert widget.status == "done"
    widget.set_result("timed out after 1s\nHELLO_BEFORE_SLEEP")
    assert widget.status == "done"
    widget.set_result("noop: old_str and new_str are identical in a.py; no change")
    assert widget.status == "done"
    widget.set_result("old_str not found in a.py\nclosest lines")
    assert widget.status == "done"
    widget.set_result("error: failed to run command: boom")
    assert widget.status == "failed"


def test_ask_user_structured_validation() -> None:
    from coding_agent.tools.ask_user import AskUserArgs
    from pydantic import ValidationError

    with pytest.raises(ValidationError, match="unique"):
        AskUserArgs(questions=[{"id": "same", "question": "A?"}, {"id": "same", "question": "B?"}])
    with pytest.raises(ValidationError, match="either"):
        AskUserArgs(question="A?", questions=[{"id": "a", "question": "A?"}])
    AskUserArgs(questions=[{
        "id": "db",
        "question": "Which db?",
        "options": [{"label": "SQLite"}, {"label": "Postgres", "recommended": True}],
    }])


def test_ask_user_questions_are_sent_as_one_form(tmp_path: Path) -> None:
    from types import SimpleNamespace

    class Interaction:
        def __init__(self) -> None:
            self.requests: list[dict[str, object]] = []

        async def request_user_input(self, *, question: str, **kwargs: object) -> str:
            self.requests.append({"question": question, **kwargs})
            return json.dumps({"answers": {"db": "Postgres", "features": "History"}})

    interaction = Interaction()
    questions = [
        {"id": "db", "header": "Database", "question": "Which db?",
         "options": [{"label": "SQLite"}, {"label": "Postgres", "recommended": True}]},
        {"id": "features", "header": "Features", "question": "Which features?",
         "options": [{"label": "History"}, {"label": "Search"}], "multi_select": True},
    ]
    result = asyncio.run(AskUserTool(str(tmp_path)).execute(
        sink=SimpleNamespace(interaction=interaction),  # type: ignore[arg-type]
        args={"questions": questions},
    ))
    assert json.loads(result) == {"answers": {"db": "Postgres", "features": ["History"]}}
    assert len(interaction.requests) == 1
    request = interaction.requests[0]
    assert request["choices"] == ["SQLite", "Postgres"]
    metadata = request["metadata"]
    assert isinstance(metadata, dict)
    assert metadata["question_index"] == 1 and metadata["question_count"] == 2
    assert metadata["questions"][0]["options"][1]["recommended"] is True


def test_ask_user_questions_fall_back_to_one_question_at_a_time(tmp_path: Path) -> None:
    from types import SimpleNamespace

    class Interaction:
        def __init__(self) -> None:
            self.requests: list[dict[str, object]] = []
            self.answers = iter(["SQLite", "History"])

        async def request_user_input(self, *, question: str, **kwargs: object) -> str:
            self.requests.append({"question": question, **kwargs})
            return next(self.answers)

    interaction = Interaction()
    questions = [
        {"id": "db", "header": "Database", "question": "Which db?",
         "options": [{"label": "SQLite"}, {"label": "Postgres"}]},
        {"id": "features", "header": "Features", "question": "Which features?",
         "options": [{"label": "History"}, {"label": "Search"}], "multi_select": True},
    ]
    result = asyncio.run(AskUserTool(str(tmp_path)).execute(
        sink=SimpleNamespace(interaction=interaction),  # type: ignore[arg-type]
        args={"questions": questions},
    ))
    assert json.loads(result) == {"answers": {"db": "SQLite", "features": ["History"]}}
    assert [request["question"] for request in interaction.requests] == ["Which db?", "Which features?"]
    first_metadata = interaction.requests[0]["metadata"]
    second_metadata = interaction.requests[1]["metadata"]
    assert isinstance(first_metadata, dict) and isinstance(second_metadata, dict)
    assert "questions" in first_metadata and "questions" not in second_metadata
    assert second_metadata["question_index"] == 2 and second_metadata["question_count"] == 2


def test_ask_user_without_an_answer_fails_the_call(tmp_path: Path) -> None:
    async def ask(tool: AskUserTool, **args: object) -> str:
        return await tool.execute(sink=None, args={"question": "Which db?", "activity": {"verb": "Asking", "reason": "Need a choice"}, **args})

    with pytest.raises(AskUserFailed, match="^interactive user questions require"):
        asyncio.run(ask(AskUserTool(str(tmp_path))))
    unattended = AskUserTool(str(tmp_path), unattended=True)
    with pytest.raises(AskUserFailed) as failed:
        asyncio.run(ask(unattended, choices=["sqlite", "postgres"], default="sqlite"))
    assert str(failed.value) == (
        "no human available; pick the safest reasonable option and continue\n"
        "default: sqlite\nchoices: sqlite, postgres"
    )
    with pytest.raises(AskUserFailed, match="non-empty"):
        asyncio.run(unattended.run("  "))
