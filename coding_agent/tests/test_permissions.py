"""Tests for the approval policy: shell parsing, built-in allowlists, and rules."""

from __future__ import annotations

import asyncio
import os
import random
import subprocess
from pathlib import Path

import pytest
from coding_agent.addons.approvals import (
    ALLOW_ALWAYS,
    ALLOW_ONCE,
    ALLOW_SESSION,
    DENY,
    ApprovalAddon,
    ApprovalPolicy,
)
from coding_agent.config.config import ApprovalConfig, load_coding_agent_config
from coding_agent.permissions.rules import KNOWN_TOOLS, PolicyRule, evaluate_policy, session_rule_for
from coding_agent.permissions.shell import analyze_shell
from pydantic import ValidationError
from scripted_registry import ScriptedRegistry

from coding_agent import CodingAgent
from core_harness import EventSink, HumanInteraction


def _action(workspace: Path, command: str, config: ApprovalConfig | None = None) -> str:
    return ApprovalPolicy(workspace).evaluate(config or ApprovalConfig(), "bash", {"command": command}).action


def _argvs(command: str) -> list[tuple[str, ...]]:
    return [item.argv for item in analyze_shell(command).commands]


def test_plain_commands_parse_to_the_argv_the_shell_runs() -> None:
    line = """rg "a && b | c" 'src dir'/x\\ y | head -n 20 && git log --format="%h \\"q\\"" 2>/dev/null"""
    assert _argvs(line) == [
        ("rg", "a && b | c", "src dir/x y"),
        ("head", "-n", "20"),
        ("git", "log", '--format=%h "q"'),
    ]
    assert analyze_shell(line).plain
    assert analyze_shell("pytest -q 2>&1 | tail -20").plain


@pytest.mark.parametrize("command", [
    "git status $(id)",
    "git status `id`",
    "git status $HOME",
    "git status $'\\'' ; rm victim #'",
    "git status # it's fine\nrm victim",
    "git status \\\n--output=x",
    "git status > out.txt",
    "git status 2>&1foo",
    "git status -n52>&1",
    "git status |& head",
    "git status & rm x",
    "head < /etc/passwd",
    "wc -l <<< hello",
    "cat <<EOF\nx\nEOF",
    "(git status)",
    "{ git status; }",
    "PAGER=x git log",
    "if true; then git status; fi",
    "git diff *",
    "git diff {--output=x,}",
    "git diff\u00a0x",
    "git diff\rx",
    "git status 'unclosed",
    "",
])
def test_anything_beyond_literal_words_is_not_plain(command: str) -> None:
    assert not analyze_shell(command).plain


def test_words_after_a_redirect_stay_arguments(tmp_path: Path) -> None:
    assert _argvs("git log 2>/dev/null --output=x") == [("git", "log", "--output=x")]
    assert _action(tmp_path, "git log 2>/dev/null --output=x") == "ask"


def test_plain_analysis_agrees_with_real_shells(tmp_path: Path) -> None:
    bin_dir, workspace, calls = tmp_path / "bin", tmp_path / "work", tmp_path / "calls"
    for folder in (bin_dir, workspace, calls):
        folder.mkdir()
    for name in ("git", "rm"):
        stub = bin_dir / name
        stub.write_text(f"#!/bin/sh\nprintf '%s\\001' {name} \"$@\" > {calls}/$$\n", encoding="utf-8")
        stub.chmod(0o755)
    atoms = [
        "git", "rm", " ", " ", " ", "--output=v", "-n5", "a", "'", "'", '"', '"', "\\", "\\\n", "\n", ";", "&&", "|",
        "&", "#", " #", "$'", "(", ")", "{a,b}", "*", ">", "2>&1", "2>/dev/null", ">/dev/null", "1", "\t", "\r", "\u00a0",
    ]
    choose = random.Random(296)
    checked = 0
    for _ in range(6000):
        command = "git " + "".join(choose.choice(atoms) for _ in range(choose.randint(1, 10)))
        analysis = analyze_shell(command)
        if not analysis.plain:
            continue
        checked += 1
        subprocess.run(["/bin/sh", "-c", command], cwd=workspace, env={"PATH": str(bin_dir)}, capture_output=True, check=False)
        executed = set()
        for call in calls.iterdir():
            executed.add(tuple(call.read_text(encoding="utf-8").split("\x01")[:-1]))
            call.unlink()
        assert executed <= {item.argv for item in analysis.commands}, command
        assert os.listdir(workspace) == [], command
    assert checked > 100


@pytest.mark.parametrize("command", [
    "git status",
    "git status -sb && git diff --stat HEAD~1 -- src/*.py",
    "git log --oneline -5 --format='%h %s' 2>/dev/null | head -n 3",
    "git show HEAD:README.md",
    "git branch -a",
    "git branch --list 'feat/*'",
    "git branch --contains HEAD --sort=-committerdate",
    "git tag -l 'v*'",
    "git remote -v",
    "git remote get-url origin",
    "rg -n --glob '*.py' 'def (a|b)' src | wc -l",
    "grep -rn needle .",
    "ruff check . --output-format=concise",
    "date -u +%s",
])
def test_read_only_commands_run_without_a_prompt(tmp_path: Path, command: str) -> None:
    assert _action(tmp_path, command) == "allow"
    assert _action(tmp_path, command, ApprovalConfig(use_default_rules=False)) == "ask"


@pytest.mark.parametrize("command", [
    "git status # it's fine\nrm victim",
    "git status && rm -rf /tmp/foo",
    'git diff "--output=victim"',
    "git diff --out'put'=victim",
    "git diff --outpu=victim",
    "git show --output=.git/config",
    "git diff --textconv",
    "git log --ext-diff",
    "git -C elsewhere status",
    "git -c core.fsmonitor=x status",
    "git push origin main",
    "git branch new",
    "git branch -a new",
    "git branch --format --list new",
    "git branch --sort --list new",
    "git branch --delete main",
    "git branch -D main",
    "git tag v1.0",
    "git tag -n v1.0",
    "git tag --delete v1.0",
    "git remote -v add evil https://example.com/x.git",
    "git remote -v remove origin",
    "git remote show origin",
    'rg "--pre" ./x.sh needle',
    "rg --pr\\e ./x.sh needle",
    "rg --hostname-bin ./x.sh needle",
    "ruff check --fix .",
    'ruff check "--fix" .',
    "ruff check --add-noqa .",
    "ruff format .",
    "date -s 2026-01-01",
    "./git status",
])
def test_commands_that_write_or_execute_ask(tmp_path: Path, command: str) -> None:
    assert _action(tmp_path, command) == "ask"


@pytest.mark.parametrize("command", [
    "pytest -q", "uv run pytest -q 2>&1 | tail -20", "uv run ruff check .", "mypy src", "npm test", "cargo test",
    "go test ./...",
])
def test_test_runners_ask_unless_enabled(tmp_path: Path, command: str) -> None:
    assert _action(tmp_path, command) == "ask"
    enabled = ApprovalConfig(allow_test_runners=True)
    assert _action(tmp_path, command, enabled) == "allow"
    assert _action(tmp_path, f"{command}; rm -rf x", enabled) == "ask"


def test_git_control_files_ask_because_git_runs_commands_from_them(tmp_path: Path) -> None:
    policy, config = ApprovalPolicy(tmp_path), ApprovalConfig()
    (tmp_path / "link").symlink_to(tmp_path / ".git")
    for path in (".git/config", ".GIT/config", "sub/.git/config", "link/config", "~/.gitconfig", "~/.config/git/config"):
        for tool in ("write_file", "patch"):
            arguments = {"path": path, "content": "x", "old_str": "a", "new_str": "b"}
            assert "Git can run commands" in policy.prompt_for(config, tool, arguments), (tool, path)
    assert policy.prompt_for(config, "write_file", {"path": ".gitignore", "content": "x"}) == ""
    assert policy.prompt_for(config, "write_file", {"path": "src/config", "content": "x"}) == ""


def test_git_asks_inside_a_planted_bare_repository(tmp_path: Path) -> None:
    workspace = tmp_path / "pkg"
    workspace.mkdir()
    assert _action(workspace, "git status") == "allow"
    for name in ("HEAD", "objects", "refs"):
        (workspace / name).mkdir()
    assert _action(workspace, "git status") == "ask"
    (workspace / ".git").mkdir()
    assert _action(workspace, "git status") == "allow"


@pytest.mark.parametrize("command", [
    "curl x", "(curl x)", "echo $(curl x)", "echo `curl x`", "if true; then curl x; fi", "FOO=1 curl x", "env -u A B=1 curl x",
    "/usr/bin/curl x", "'cu'rl x", "sudo -u me curl x", "timeout -k 1 5 curl x", "echo x | xargs -n 1 curl",
    "bash -lc 'cd /tmp && curl x'", "eval 'curl x'", "find . -exec curl {} ;", "f() { curl x; }; f", "git status # '\ncurl x",
])
def test_deny_rules_see_through_shell_syntax(tmp_path: Path, command: str) -> None:
    config = ApprovalConfig(mode="always_allow", deny=["bash:re:^curl\\b"])
    assert _action(tmp_path, command, config) == "deny"
    assert _action(tmp_path, "rg curl src", config) == "allow"


def test_rules_that_could_never_match_are_config_errors(tmp_path: Path) -> None:
    for pattern, message in (
        ("bash:re:rm\\s+(-rf", "not a valid regex"),
        ("bsh:rm *", "unknown tool 'bsh'"),
        ("code_mode:*", "unknown tool 'code_mode'"),
        ("search:secret*", "can only match every call"),
    ):
        for field in ("allow", "ask", "deny"):
            with pytest.raises(ValidationError, match=message):
                ApprovalConfig(**{field: [pattern]})
    with pytest.raises(ValidationError, match="unknown tool"):
        ApprovalConfig(rules=[{"tool": "bsh", "action": "deny"}])
    path = tmp_path / "config.json"
    path.write_text('{"approvals": {"deny": ["bash:re:("]}}', encoding="utf-8")
    with pytest.raises(ValueError, match="not a valid regex"):
        load_coding_agent_config(path=path)


def test_deny_covers_every_built_in_tool(tmp_path: Path) -> None:
    agent = CodingAgent(registry=ScriptedRegistry({}), model_id="fake:test", workspace=tmp_path)
    assert set(agent.harness.tools) <= KNOWN_TOOLS
    arguments = {
        "command": "ls", "path": "a", "query": "q", "action": "call", "server": "s", "tool": "t", "url": "http://localhost",
    }
    for mode in ("ask", "always_allow"):
        for tool in KNOWN_TOOLS:
            config = ApprovalConfig(mode=mode, deny=[f"{tool}:*"])
            assert ApprovalPolicy(tmp_path).evaluate(config, tool, arguments).action == "deny", tool
        config = ApprovalConfig(mode=mode, deny=["addon:deploy:*"])
        assert ApprovalPolicy(tmp_path).evaluate(config, "deploy", {}).action == "deny"


def test_allow_rules_must_cover_every_command(tmp_path: Path) -> None:
    for pattern in ("bash:re:^npm run .*$", "npm run *"):
        config = ApprovalConfig(allow=[pattern])
        assert _action(tmp_path, "npm run build", config) == "allow"
        assert _action(tmp_path, "npm run build && git status", config) == "allow"
        for command in (
            "npm run build; rm -rf ~/work", "npm run $(rm -rf x)", "npm run x > ~/.zshrc", "npm run x # '\nrm y",
        ):
            assert _action(tmp_path, command, config) == "ask", command


def test_allow_rules_written_out_in_full_or_as_a_star_cover_the_whole_line(tmp_path: Path) -> None:
    line = "cd web && npm run build > log"
    assert _action(tmp_path, line, ApprovalConfig(allow=[line])) == "allow"
    assert _action(tmp_path, f"{line}; rm x", ApprovalConfig(allow=[line])) == "ask"
    assert _action(tmp_path, "echo $(date)", ApprovalConfig(allow=["bash:*"])) == "allow"


def test_session_grants_are_literal(tmp_path: Path) -> None:
    policy, config = ApprovalPolicy(tmp_path), ApprovalConfig()

    def granted(tool: str, approved: dict, later: dict) -> str:
        rule = session_rule_for(tool, approved, tmp_path)
        assert rule is not None
        return policy.evaluate(config, tool, later, session_rules=[rule]).action

    assert granted("bash", {"command": "rm *.log"}, {"command": "rm *.log"}) == "allow"
    assert granted("bash", {"command": "rm *.log"}, {"command": "rm -rf src x.log"}) == "ask"
    page = tmp_path / "app" / "[slug]" / "page.tsx"
    page.parent.mkdir(parents=True)
    page.write_text("x", encoding="utf-8")
    assert granted("write_file", {"path": "app/[slug]/page.tsx"}, {"path": str(page)}) == "allow"


def test_regex_rules_precedence_and_tool_scoping(tmp_path: Path) -> None:
    config = ApprovalConfig(
        rules=[
            PolicyRule(tool="bash", match=r"^npm\s+run\s+", regex=True, action="allow"),
            PolicyRule(tool="bash", match=r"rm\s+-rf", regex=True, action="deny", reason="destructive"),
            PolicyRule(tool="bash", match=r"^npm\s+run\s+deploy\b", regex=True, action="ask", reason="deploy"),
            PolicyRule(tool="write_file|patch", match=r"(^|/)\.env(\.|$)", regex=True, action="deny", reason="secret file"),
        ]
    )
    policy = ApprovalPolicy(tmp_path)

    assert policy.evaluate(config, "bash", {"command": "npm run lint"}).action == "allow"
    ask_decision = policy.evaluate(config, "bash", {"command": "npm run deploy"})
    assert ask_decision.action == "ask"
    assert ask_decision.reason == "deploy"

    deny_decision = policy.evaluate(config, "bash", {"command": "npm run lint && rm -rf dist"})
    assert deny_decision.action == "deny"
    assert deny_decision.reason == "destructive"

    env_write = policy.evaluate(config, "write_file", {"path": ".env.local"})
    assert env_write.action == "deny"
    assert env_write.reason == "secret file"
    assert policy.evaluate(config, "read_file", {"path": ".env.local"}).action == "allow"


def test_string_rule_syntax_supports_tool_prefix_and_regex(tmp_path: Path) -> None:
    decision = evaluate_policy(
        "bash",
        {"command": "curl https://example.com"},
        tmp_path,
        deny=["bash:re:^curl\\s+"],
        default_action="ask",
    )
    assert decision.action == "deny"

    allowed = evaluate_policy(
        "bash",
        {"command": "npm run build"},
        tmp_path,
        allow=["bash:re:^npm\\s+run\\b"],
        default_action="ask",
    )
    assert allowed.action == "allow"

    blocked_chain = evaluate_policy(
        "bash",
        {"command": "npm run build && rm -rf /"},
        tmp_path,
        allow=["bash:re:^npm\\s+run\\b"],
        default_action="ask",
    )
    assert blocked_chain.action == "ask"


def test_auto_mode_allows_everything_without_prompting_while_honoring_explicit_deny(tmp_path: Path) -> None:
    sink = EventSink()
    addon = ApprovalAddon(tmp_path, sink, approvals=ApprovalConfig(mode="always_allow"))
    assert asyncio.run(addon.before_tool(tool_name="bash", arguments={"command": "rm -rf /tmp/x"})) is None
    assert asyncio.run(addon.before_tool(tool_name="web_search", arguments={"query": "anything"})) is None
    assert sink.events == []

    guarded = ApprovalAddon(
        tmp_path,
        sink,
        approvals=ApprovalConfig(mode="always_allow", deny=["bash:re:rm\\s+-rf"]),
    )
    denied = asyncio.run(guarded.before_tool(tool_name="bash", arguments={"command": "rm -rf /tmp/x"}))
    assert denied is not None and "denied by rule" in denied


def test_allow_for_session_scopes_grant_without_enabling_auto_mode(tmp_path: Path) -> None:
    async def scenario() -> tuple[ApprovalAddon, list[dict]]:
        sink = EventSink()
        sink.interaction = HumanInteraction(sink)
        addon = ApprovalAddon(tmp_path, sink, approvals=ApprovalConfig())

        first = asyncio.create_task(addon.before_tool(tool_name="bash", arguments={"command": "python -c 'print(1)'"}))
        await asyncio.sleep(0)
        asked = [e.payload for e in sink.events if e.event_type == "question_asked"]
        assert len(asked) == 1
        assert asked[0]["choices"] == [ALLOW_ONCE, ALLOW_SESSION, ALLOW_ALWAYS, DENY]
        sink.interaction.answer(asked[0]["request_id"], ALLOW_SESSION)
        assert await first is None

        assert addon.approvals is not None and addon.approvals.mode == "ask"
        assert await addon.before_tool(tool_name="bash", arguments={"command": "python -c 'print(1)'"}) is None

        third = asyncio.create_task(
            addon.before_tool(tool_name="bash", arguments={"command": "python -c 'import os; os.system(\"id\")'"})
        )
        await asyncio.sleep(0)
        asked_after = [e.payload for e in sink.events if e.event_type == "question_asked"]
        assert len(asked_after) == 2
        sink.interaction.answer(asked_after[1]["request_id"], DENY)
        assert await third == "tool call denied by user"
        return addon, asked_after

    addon, asked = asyncio.run(scenario())
    assert len(asked) == 2
    assert len(addon.session_rules) == 1
    assert session_rule_for("mcp", {"action": "call", "server": "gh", "tool": "list"}, tmp_path) is not None
