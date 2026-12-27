"""Regex and glob permission policy engine for non-auto mode."""

from __future__ import annotations

import os
import re
import shlex
from dataclasses import dataclass
from fnmatch import fnmatchcase
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal, Mapping, Sequence
from urllib.parse import urlparse

from pydantic import BaseModel, ConfigDict

from coding_agent.policy.shell import analyze_shell

PolicyAction = Literal["allow", "ask", "deny"]

KNOWN_TOOLS = frozenset({
    "*",
    "bash",
    "browser",
    "code_mode",
    "generate_image",
    "mcp",
    "patch",
    "read_file",
    "search",
    "spawn_agent",
    "web_search",
    "write_file",
})

SUBJECT_FIELDS: dict[str, str] = {
    "bash": "command",
    "write_file": "path",
    "patch": "path",
    "generate_image": "path",
    "read_file": "path",
    "web_search": "query",
}

_SUBCOMMAND_BINARIES = frozenset({
    "cargo",
    "docker",
    "gh",
    "git",
    "go",
    "kubectl",
    "npm",
    "pip",
    "pnpm",
    "python",
    "python3",
    "ruff",
    "uv",
    "yarn",
})


class PolicyRule(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tool: str = "*"
    match: str = "*"
    regex: bool = False
    action: PolicyAction = "ask"
    reason: str = ""

    def label(self) -> str:
        prefix = f"{self.tool}:" if self.tool != "*" else ""
        kind = "re:" if self.regex else ""
        return f"{prefix}{kind}{self.match}"


@dataclass(frozen=True)
class PolicyDecision:
    action: PolicyAction
    rule: str = ""
    reason: str = ""


DEFAULT_SAFE_BASH_RULES: tuple[PolicyRule, ...] = (
    PolicyRule(
        tool="bash",
        match=r"^git\s+(status|diff|log|show|rev-parse|describe|ls-files|check-ignore)(\s|$)",
        regex=True,
        action="allow",
        reason="read-only git inspection",
    ),
    PolicyRule(
        tool="bash",
        match=r"^git\s+branch(?=\s|$)(?!.*\s-(d|D|m|M|c|C)\b)",
        regex=True,
        action="allow",
        reason="read-only git branch listing",
    ),
    PolicyRule(
        tool="bash",
        match=r"^git\s+tag(?=\s|$)(?!.*\s-(d|f)\b)",
        regex=True,
        action="allow",
        reason="read-only git tag listing",
    ),
    PolicyRule(
        tool="bash",
        match=r"^git\s+remote\s+(-v|show)(\s|$)",
        regex=True,
        action="allow",
        reason="read-only git remote inspection",
    ),
    PolicyRule(
        tool="bash",
        match=r"^(rg|grep|head|tail|wc|which|type|pwd|whoami|uname|date)(\s|$)",
        regex=True,
        action="allow",
        reason="read-only shell inspection",
    ),
    PolicyRule(
        tool="bash",
        match=r"^(pytest|uv\s+run\s+(pytest|ruff|mypy|pyright)|ruff\s+check|mypy|pyright|npm\s+test|pnpm\s+test|cargo\s+test|go\s+test)(\s|$)",
        regex=True,
        action="allow",
        reason="local test or lint runner",
    ),
)


def parse_rule_string(pattern: str, action: PolicyAction) -> PolicyRule:
    raw = pattern.strip()
    tool = "*"
    rest = raw
    if ":" in raw:
        head, tail = raw.split(":", 1)
        if head in KNOWN_TOOLS:
            tool, rest = head, tail
    if rest.startswith("re:"):
        return PolicyRule(tool=tool, match=rest[3:], regex=True, action=action)
    return PolicyRule(tool=tool, match=rest, regex=False, action=action)


def tool_subjects(
    tool_name: str, arguments: Mapping[str, Any], workspace: Path, *, scoped: bool = False
) -> set[str]:
    if tool_name == "mcp":
        if str(arguments.get("action") or "").strip() != "call":
            return set()
        server = str(arguments.get("server") or "").strip()
        tool = str(arguments.get("tool") or "").strip()
        if not (server and tool):
            return set()
        return {f"{server}/{tool}", f"mcp:{server}/{tool}"} if scoped else {f"mcp:{server}/{tool}"}
    if tool_name == "browser":
        action = str(arguments.get("action") or "").strip()
        url = str(arguments.get("url") or "").strip()
        if not action:
            return set()
        prefixed = {f"browser:{action}", f"browser:{action}:{url}"} if url else {f"browser:{action}"}
        if not scoped:
            return prefixed
        unprefixed = {action, f"{action}:{url}"} if url else {action}
        return prefixed | unprefixed
    field = SUBJECT_FIELDS.get(tool_name)
    raw = str(arguments.get(field) or "").strip() if field else ""
    if not raw:
        return set()
    if field == "command":
        return {raw}
    if field == "query":
        return {raw, f"{tool_name}:{raw}"} if scoped else {f"{tool_name}:{raw}"}
    joined = os.path.join(workspace, os.path.expanduser(raw))
    absolute, resolved = os.path.normpath(joined), str(Path(joined).resolve())
    return {absolute, resolved, os.path.relpath(absolute, workspace)}


def evaluate_policy(
    tool_name: str,
    arguments: Mapping[str, Any],
    workspace: Path,
    *,
    rules: Sequence[PolicyRule] = (),
    allow: Sequence[str] = (),
    ask: Sequence[str] = (),
    deny: Sequence[str] = (),
    session_rules: Sequence[PolicyRule] = (),
    use_default_rules: bool = True,
    default_action: PolicyAction = "allow",
) -> PolicyDecision:
    all_rules = (
        tuple(parse_rule_string(p, "deny") for p in deny),
        tuple(parse_rule_string(p, "ask") for p in ask),
        tuple(parse_rule_string(p, "allow") for p in allow),
    )
    deny_rules = [r for r in (*all_rules[0], *rules) if r.action == "deny"]
    ask_rules = [r for r in (*all_rules[1], *rules) if r.action == "ask"]
    explicit_allow_rules = [r for r in (*all_rules[2], *rules, *session_rules) if r.action == "allow"]

    if tool_name == "bash":
        return _evaluate_bash(
            str(arguments.get("command") or "").strip(),
            deny_rules=deny_rules,
            ask_rules=ask_rules,
            explicit_allow_rules=explicit_allow_rules,
            use_default_rules=use_default_rules,
            default_action=default_action,
        )

    unscoped_subjects = tool_subjects(tool_name, arguments, workspace, scoped=False)
    scoped_subjects = tool_subjects(tool_name, arguments, workspace, scoped=True)
    for action, group in (("deny", deny_rules), ("ask", ask_rules), ("allow", explicit_allow_rules)):
        matched = _first_match(group, tool_name, unscoped_subjects, scoped_subjects=scoped_subjects)
        if matched is not None:
            return PolicyDecision(action=action, rule=matched.label(), reason=matched.reason)
    return PolicyDecision(action=default_action)


def session_rule_for(tool_name: str, arguments: Mapping[str, Any], workspace: Path) -> PolicyRule | None:
    if tool_name == "bash":
        command = str(arguments.get("command") or "").strip()
        if not command:
            return None
        analysis = analyze_shell(command)
        if len(analysis.segments) == 1 and not analysis.has_substitution and not analysis.has_redirect:
            prefix = _bash_prefix_pattern(analysis.segments[0])
            if prefix:
                return PolicyRule(tool="bash", match=prefix, regex=True, action="allow", reason="allowed for session")
        return PolicyRule(tool="bash", match=f"^{re.escape(command)}$", regex=True, action="allow", reason="allowed for session")
    if tool_name == "mcp":
        server = str(arguments.get("server") or "").strip()
        tool = str(arguments.get("tool") or "").strip()
        return PolicyRule(tool="mcp", match=f"{server}/{tool}", action="allow", reason="allowed for session") if server and tool else None
    if tool_name == "browser":
        url = str(arguments.get("url") or "").strip()
        parsed = urlparse(url)
        if parsed.scheme and parsed.netloc:
            return PolicyRule(tool="browser", match=f"open:{parsed.scheme}://{parsed.netloc}*", action="allow", reason="allowed for session")
        return PolicyRule(tool="browser", match="open*", action="allow", reason="allowed for session")
    if tool_name == "web_search":
        return PolicyRule(tool="web_search", match="*", action="allow", reason="allowed for session")
    field = SUBJECT_FIELDS.get(tool_name)
    raw = str(arguments.get(field) or "").strip() if field else ""
    if not raw:
        return None
    resolved = str(Path(os.path.join(workspace, os.path.expanduser(raw))).resolve())
    return PolicyRule(tool=tool_name, match=resolved, action="allow", reason="allowed for session")


def _evaluate_bash(
    command: str,
    *,
    deny_rules: Sequence[PolicyRule],
    ask_rules: Sequence[PolicyRule],
    explicit_allow_rules: Sequence[PolicyRule],
    use_default_rules: bool,
    default_action: PolicyAction,
) -> PolicyDecision:
    if not command:
        return PolicyDecision(action=default_action)
    analysis = analyze_shell(command)
    candidates = {command, *analysis.segments}

    denied = _first_match(deny_rules, "bash", candidates)
    if denied is not None:
        return PolicyDecision(action="deny", rule=denied.label(), reason=denied.reason)

    asked = _first_match(ask_rules, "bash", candidates)
    if asked is not None:
        return PolicyDecision(action="ask", rule=asked.label(), reason=asked.reason)

    direct_allow = _first_match(explicit_allow_rules, "bash", {command})
    if direct_allow is not None and not analysis.has_substitution and not analysis.has_redirect and len(analysis.segments) <= 1:
        return PolicyDecision(action="allow", rule=direct_allow.label(), reason=direct_allow.reason)

    segment_allows = (*explicit_allow_rules, *(DEFAULT_SAFE_BASH_RULES if use_default_rules else ()))
    if analysis.segments and not analysis.has_substitution and not analysis.has_redirect:
        matched_rules = [_first_match(segment_allows, "bash", {seg}) for seg in analysis.segments]
        if all(m is not None for m in matched_rules):
            first = matched_rules[0]
            assert first is not None
            return PolicyDecision(action="allow", rule=first.label(), reason=first.reason)

    if direct_allow is not None and len(analysis.segments) > 1 and direct_allow.regex and direct_allow.match.startswith("^") and direct_allow.match.endswith("$"):
        return PolicyDecision(action="allow", rule=direct_allow.label(), reason=direct_allow.reason)

    return PolicyDecision(action=default_action)


def _first_match(
    rules: Sequence[PolicyRule],
    tool_name: str,
    subjects: set[str],
    *,
    scoped_subjects: set[str] | None = None,
) -> PolicyRule | None:
    if not subjects and not scoped_subjects:
        return None
    for rule in rules:
        if not _tool_matches(rule.tool, tool_name):
            continue
        pool = scoped_subjects if (rule.tool != "*" and scoped_subjects is not None) else subjects
        if any(_value_matches(rule, subject) for subject in pool):
            return rule
    return None


def _tool_matches(rule_tool: str, tool_name: str) -> bool:
    if rule_tool == "*":
        return True
    return tool_name in {part.strip() for part in rule_tool.split("|")}


def _value_matches(rule: PolicyRule, subject: str) -> bool:
    if rule.regex:
        compiled = _compile_regex(rule.match)
        return bool(compiled and compiled.search(subject))
    return fnmatchcase(subject, rule.match)


@lru_cache(maxsize=256)
def _compile_regex(pattern: str) -> re.Pattern[str] | None:
    try:
        return re.compile(pattern)
    except re.error:
        return None


def _bash_prefix_pattern(segment: str) -> str:
    try:
        tokens = shlex.split(segment)
    except ValueError:
        return ""
    if not tokens:
        return ""
    head = tokens[0]
    if head in _SUBCOMMAND_BINARIES and len(tokens) >= 2 and not tokens[1].startswith("-"):
        return rf"^{re.escape(head)}\s+{re.escape(tokens[1])}(\s|$)"
    return rf"^{re.escape(head)}(\s|$)"
