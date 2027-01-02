"""Permission rules for tool calls, and the policy that evaluates them."""

from __future__ import annotations

import os
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from fnmatch import fnmatchcase
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal, Self
from urllib.parse import urlparse

from pydantic import BaseModel, ConfigDict, model_validator

from coding_agent.permissions.safe_commands import is_read_only, is_test_runner
from coding_agent.permissions.shell import ShellCommand, analyze_shell, rule_texts

PolicyAction = Literal["allow", "ask", "deny"]

ANY = "*"
ADDON_PREFIX = "addon:"
TOOLS_WITHOUT_SUBJECT = frozenset({
    "ask_user",
    "codemode",
    "create_artifact",
    "memory",
    "memory_get",
    "memory_search",
    "message_agent",
    "read_thread",
    "search",
    "spawn_agent",
})
KNOWN_TOOLS = TOOLS_WITHOUT_SUBJECT | {
    "bash",
    "browser",
    "generate_image",
    "mcp",
    "patch",
    "read_file",
    "web_search",
    "write_file",
}

SUBJECT_FIELDS: dict[str, str] = {
    "bash": "command",
    "write_file": "path",
    "patch": "path",
    "generate_image": "path",
    "read_file": "path",
    "web_search": "query",
}


_RULE_STRING_TOOL = re.compile(r"(?:addon:)?[A-Za-z_][A-Za-z0-9_|-]+(?=:)")


class PolicyRule(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tool: str = ANY
    match: str = ANY
    regex: bool = False
    exact: bool = False
    action: PolicyAction = "ask"
    reason: str = ""

    @model_validator(mode="after")
    def _can_match(self) -> Self:
        if self.regex and self.exact:
            raise ValueError(f"approval rule {self.label()!r} cannot be both regex and exact")
        if self.regex:
            try:
                _compile_regex(self.match)
            except re.error as exc:
                raise ValueError(f"approval rule {self.label()!r} is not a valid regex: {exc}") from exc
        for name in self.tool.split("|"):
            self._check_tool(name.strip())
        return self

    def _check_tool(self, name: str) -> None:
        if name == ANY or name.startswith(ADDON_PREFIX):
            return
        if name not in KNOWN_TOOLS:
            raise ValueError(
                f"approval rule {self.label()!r} names an unknown tool {name!r}; "
                f"write '{ADDON_PREFIX}{name}' if an addon provides it"
            )
        if name in TOOLS_WITHOUT_SUBJECT and (self.regex or self.match != ANY):
            raise ValueError(f"approval rule {self.label()!r} can only match every call: use '{name}:{ANY}'")

    def covers(self, tool_name: str) -> bool:
        names = {name.strip().removeprefix(ADDON_PREFIX) for name in self.tool.split("|")}
        return ANY in names or tool_name in names

    def matches(self, subject: str) -> bool:
        if self.exact:
            return subject == self.match
        if self.regex:
            return _compile_regex(self.match).search(subject) is not None
        return fnmatchcase(subject, self.match)

    def label(self) -> str:
        prefix = f"{self.tool}:" if self.tool != ANY else ""
        kind = "re:" if self.regex else ""
        return f"{prefix}{kind}{self.match}"


@dataclass(frozen=True)
class PolicyDecision:
    action: PolicyAction
    rule: str = ""
    reason: str = ""


READ_ONLY_COMMAND = PolicyDecision(action="allow", rule="read-only command")
TEST_RUNNER = PolicyDecision(action="allow", rule="test runner")


def parse_rule_string(pattern: str, action: PolicyAction) -> PolicyRule:
    raw = pattern.strip()
    prefix = _RULE_STRING_TOOL.match(raw)
    tool, rest = ANY, raw
    if prefix is not None and prefix[0] != "re":
        tool, rest = prefix[0], raw[prefix.end() + 1:]
    regex = rest.startswith("re:")
    return PolicyRule(tool=tool, match=rest[3:] if regex else rest, regex=regex, action=action)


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
    if field is None:
        return {""}
    raw = str(arguments.get(field) or "").strip()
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
    allow_test_runners: bool = False,
    default_action: PolicyAction = "allow",
) -> PolicyDecision:
    listed = [
        *(parse_rule_string(pattern, "deny") for pattern in deny),
        *(parse_rule_string(pattern, "ask") for pattern in ask),
        *(parse_rule_string(pattern, "allow") for pattern in allow),
        *rules,
        *session_rules,
    ]
    candidates = [rule for rule in listed if rule.covers(tool_name)]
    by_action = {
        action: [rule for rule in candidates if rule.action == action] for action in ("deny", "ask", "allow")
    }
    if tool_name == "bash":
        command = str(arguments.get("command") or "").strip()
        texts = rule_texts(command)
        for action in ("deny", "ask"):
            matched = _first_match(by_action[action], texts, texts)
            if matched is not None:
                return _decided_by(matched)
        allowed = _bash_allowance(
            command,
            by_action["allow"],
            workspace,
            use_default_rules=use_default_rules,
            allow_test_runners=allow_test_runners,
        )
        return allowed or PolicyDecision(action=default_action)

    unscoped = tool_subjects(tool_name, arguments, workspace)
    scoped = tool_subjects(tool_name, arguments, workspace, scoped=True)
    for action in ("deny", "ask", "allow"):
        matched = _first_match(by_action[action], unscoped, scoped)
        if matched is not None:
            return _decided_by(matched)
    return PolicyDecision(action=default_action)


def session_rule_for(tool_name: str, arguments: Mapping[str, Any], workspace: Path) -> PolicyRule | None:
    if tool_name == "bash":
        command = str(arguments.get("command") or "").strip()
        if not command:
            return None
        return PolicyRule(tool="bash", match=command, exact=True, action="allow", reason="allowed for session")
    if tool_name == "mcp":
        server = str(arguments.get("server") or "").strip()
        tool = str(arguments.get("tool") or "").strip()
        return PolicyRule(tool="mcp", match=f"{server}/{tool}", exact=True, action="allow", reason="allowed for session") if server and tool else None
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
    return PolicyRule(tool=tool_name, match=resolved, exact=True, action="allow", reason="allowed for session")


def _bash_allowance(
    command: str,
    rules: Sequence[PolicyRule],
    workspace: Path,
    *,
    use_default_rules: bool,
    allow_test_runners: bool,
) -> PolicyDecision | None:
    for rule in rules:
        if not rule.regex and rule.match in {ANY, command}:
            return _decided_by(rule)
    analysis = analyze_shell(command)
    if not analysis.plain:
        return None
    decisions: list[PolicyDecision] = []
    for item in analysis.commands:
        matched = next((rule for rule in rules if _allows_command(rule, item)), None)
        if matched is not None:
            decisions.append(_decided_by(matched))
        elif use_default_rules and is_read_only(item.argv, workspace):
            decisions.append(READ_ONLY_COMMAND)
        elif allow_test_runners and is_test_runner(item.argv):
            decisions.append(TEST_RUNNER)
        else:
            return None
    return decisions[0]


def _allows_command(rule: PolicyRule, command: ShellCommand) -> bool:
    if rule.regex:
        return rule.matches(command.text)
    return rule.matches(command.source) or (not rule.exact and rule.matches(command.text))


def _decided_by(rule: PolicyRule) -> PolicyDecision:
    return PolicyDecision(action=rule.action, rule=rule.label(), reason=rule.reason)


def _first_match(rules: Sequence[PolicyRule], unscoped: set[str], scoped: set[str]) -> PolicyRule | None:
    for rule in rules:
        subjects = unscoped if rule.tool == ANY else scoped
        if any(rule.matches(subject) for subject in subjects):
            return rule
    return None


@lru_cache(maxsize=256)
def _compile_regex(pattern: str) -> re.Pattern[str]:
    return re.compile(pattern)
