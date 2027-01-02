"""Product approval control plane, independent of the TUI.

The harness calls ``Addon.before_tool`` before running a tool. In auto mode
(``mode == "always_allow"``), everything that no deny rule matches runs without
a prompt. In ask mode (``mode == "ask"``), ``coding_agent.permissions`` evaluates each
tool call, and each parsed command for ``bash``, into ``allow``, ``ask``, or
``deny``. Unattended runs never prompt and emit ``auto_decision``
events instead. Child agents never prompt either, but deny rules always apply
to them.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Dict, Optional, Sequence, Union

from coding_agent.config.config import ApprovalConfig, ensure_spawn_settings
from coding_agent.permissions.rules import (
    SUBJECT_FIELDS,
    PolicyDecision,
    PolicyRule,
    evaluate_policy,
    parse_rule_string,
    session_rule_for,
    tool_subjects,
)
from coding_agent.permissions.safe_commands import controls_git
from core_harness import Addon, EventSink, ToolCall

ALLOW_ONCE = "Allow once"
ALLOW_SESSION = "Allow for session"
ALLOW_ALWAYS = "Always allow"
DENY = "Deny"
APPROVAL_CHOICES = (ALLOW_ONCE, ALLOW_SESSION, ALLOW_ALWAYS, DENY)
AUTO_DECISION = "auto_decision"
WRITE_TOOLS = frozenset({"generate_image", "patch", "write_file"})
_MAX_ANSWERED = 512


def mcp_target(arguments: Dict[str, Any]) -> str:
    if str(arguments.get("action") or "").strip() != "call":
        return ""
    server = str(arguments.get("server") or "").strip()
    tool = str(arguments.get("tool") or "").strip()
    return f"{server}/{tool}" if server and tool else ""


def rule_subjects(tool_name: str, arguments: Dict[str, Any], workspace: Path) -> set[str]:
    return tool_subjects(tool_name, arguments, workspace)


def matching_rule(
    patterns: Sequence[str], tool_name: str, arguments: Dict[str, Any], workspace: Path
) -> Optional[str]:
    if not patterns:
        return None
    decision = evaluate_policy(
        tool_name,
        arguments,
        workspace,
        rules=[parse_rule_string(pattern, "deny") for pattern in patterns],
        use_default_rules=False,
        default_action="allow",
    )
    if decision.action != "deny":
        return None
    for pattern in patterns:
        if parse_rule_string(pattern, "deny").label() == decision.rule:
            return pattern
    return decision.rule


def approval_metadata(tool_name: str, arguments: Dict[str, Any], question: str, call_id: str) -> Dict[str, Any]:
    field = SUBJECT_FIELDS.get(tool_name)
    target = str(arguments.get(field) or "").strip() if field else ""
    if tool_name == "mcp":
        target = mcp_target(arguments)
    if tool_name == "browser":
        target = str(arguments.get("url") or arguments.get("action") or "")
    written = arguments.get("content") if tool_name == "write_file" else (
        arguments.get("new_str") if tool_name == "patch" else None
    )
    return {
        "tool_name": tool_name,
        "tool_call_id": call_id,
        "target": target,
        "detail": question,
        "bytes": len(written.encode("utf-8")) if isinstance(written, str) else None,
    }


class ApprovalPolicy:

    def __init__(self, workspace: Union[str, Path]) -> None:
        self.workspace = Path(workspace).expanduser().resolve()

    def evaluate(
        self,
        config: ApprovalConfig,
        tool_name: str,
        arguments: Dict[str, Any],
        *,
        session_rules: Sequence[PolicyRule] = (),
    ) -> PolicyDecision:
        if config.mode == "always_allow":
            deny_decision = evaluate_policy(
                tool_name,
                arguments,
                self.workspace,
                rules=[r for r in config.rules if r.action == "deny"],
                deny=config.deny,
                use_default_rules=False,
                default_action="allow",
            )
            if deny_decision.action == "deny":
                return deny_decision
            return PolicyDecision(action="allow", rule="always_allow")
        default_action = "ask" if self._default_needs_prompt(config, tool_name, arguments) else "allow"
        return evaluate_policy(
            tool_name,
            arguments,
            self.workspace,
            rules=config.rules,
            allow=config.allow,
            ask=config.ask,
            deny=config.deny,
            session_rules=session_rules,
            use_default_rules=config.use_default_rules,
            allow_test_runners=config.allow_test_runners,
            default_action=default_action,
        )

    def prompt_for(
        self,
        config: ApprovalConfig,
        tool_name: str,
        arguments: Dict[str, Any],
        *,
        session_rules: Sequence[PolicyRule] = (),
    ) -> str:
        decision = self.evaluate(config, tool_name, arguments, session_rules=session_rules)
        if decision.action != "ask":
            return ""
        return self.question_for(tool_name, arguments, decision.reason)

    def interpret(
        self,
        config: ApprovalConfig,
        answer: str,
    ) -> tuple[bool, bool]:
        if config.mode == "always_allow":
            return True, False
        normalized = answer.strip().lower()
        if normalized == ALLOW_ALWAYS.lower():
            return True, True
        if normalized == ALLOW_SESSION.lower():
            return True, False
        return normalized in config.allow_answers, False

    def _default_needs_prompt(
        self,
        config: ApprovalConfig,
        tool_name: str,
        arguments: Dict[str, Any],
    ) -> bool:
        if tool_name == "bash":
            return config.require_for_bash
        if tool_name == "web_search":
            return config.require_for_web_search
        if tool_name == "mcp":
            return config.require_for_mcp and bool(mcp_target(arguments))
        if tool_name == "browser":
            return config.require_for_browser and arguments.get("action") == "open"
        if tool_name in WRITE_TOOLS and self._controls_git(arguments):
            return True
        if tool_name in {"write_file", "generate_image"}:
            path = str(arguments.get("path") or "").strip()
            return config.require_for_overwrite and bool(path) and self._exists(path)
        if tool_name == "patch" and config.require_for_broad_patch:
            old = str(arguments.get("old_str") or arguments.get("old_string") or "")
            return bool(arguments.get("replace_all")) or len(old) > config.broad_patch_chars
        return False

    def question_for(self, tool_name: str, arguments: Dict[str, Any], reason: str = "") -> str:
        question = self._question(tool_name, arguments)
        return f"{question}\n({reason})" if reason else question

    def _question(self, tool_name: str, arguments: Dict[str, Any]) -> str:
        path = str(arguments.get("path") or "").strip()
        if tool_name == "bash":
            command = str(arguments.get("command") or "").strip()
            return f"Allow bash command once?\n`{command}`"
        if tool_name == "web_search":
            query = str(arguments.get("query") or "").strip()
            return f"Allow web search once?\n`{query}`"
        if tool_name == "mcp":
            target = mcp_target(arguments)
            preview = json.dumps(arguments.get("arguments") or {}, ensure_ascii=False)
            if len(preview) > 400:
                preview = preview[:399] + "…"
            return f"Allow MCP tool call once?\n{target}\n{preview}"
        if tool_name == "browser":
            url = str(arguments.get("url") or "").strip()
            return f"Allow browser verification on this local origin?\n{url}\nA headless Chromium download may be needed."
        if tool_name in WRITE_TOOLS and self._controls_git(arguments):
            return f"Change `{path}`? Git can run commands configured there."
        if tool_name in {"write_file", "generate_image"}:
            return f"Overwrite existing file `{path}`?" if self._exists(path) else f"Create file `{path}`?"
        if tool_name == "patch":
            kind = "global" if arguments.get("replace_all") else "large"
            return f"Apply a {kind} patch to `{path}`?"
        return f"Allow `{tool_name}` tool call once?"

    def _controls_git(self, arguments: Dict[str, Any]) -> bool:
        raw = str(arguments.get("path") or "").strip()
        if not raw:
            return False
        target = self.workspace / os.path.expanduser(raw)
        return controls_git(Path(os.path.normpath(target))) or controls_git(target.resolve())

    def _exists(self, path: str) -> bool:
        try:
            candidate = Path(path).expanduser()
            target = (
                candidate.resolve()
                if candidate.is_absolute()
                else (self.workspace / candidate).resolve()
            )
            return target.exists()
        except OSError:
            return False


class ApprovalAddon(Addon):

    name = "approval"
    priority = -100

    def __init__(
        self,
        workspace: Union[str, Path],
        plane: EventSink,
        *,
        approvals: Optional[ApprovalConfig] = None,
        unattended: bool = False,
        deny_only: bool = False,
    ) -> None:
        self.policy = ApprovalPolicy(workspace)
        self.plane = plane
        self.approvals = approvals
        self.unattended = unattended
        self.deny_only = deny_only
        self.session_rules: list[PolicyRule] = []
        self._answered: dict[str, None] = {}

    def fork_for_child(self, parent_harness: Any) -> Optional["ApprovalAddon"]:
        del parent_harness
        if self.approvals is None:
            return None
        return ApprovalAddon(
            self.policy.workspace, self.plane,
            approvals=self.approvals, unattended=self.unattended, deny_only=True,
        )

    async def before_tool(
        self,
        *,
        tool_name: str,
        arguments: Dict[str, Any],
        sink: Optional[EventSink] = None,
        emit: Any = None,
        tool_call: Optional[ToolCall] = None,
        **_: Any,
    ) -> Optional[str]:
        approvals = self.approvals
        if approvals is None:
            return None
        emit = emit or self.plane.emit
        if self.unattended and tool_name == "ask_user":
            await emit(AUTO_DECISION, {"kind": "ask_user", "question": str(arguments.get("question") or "")})

        decision = self.policy.evaluate(
            approvals,
            tool_name,
            arguments,
            session_rules=self.session_rules,
        )
        if decision.action == "deny":
            rule = _display_rule(approvals.deny, decision.rule)
            await emit(AUTO_DECISION, {"kind": "approval", "tool": tool_name, "decision": "deny", "rule": rule})
            reason = f" ({decision.reason})" if decision.reason else ""
            return f"tool call denied by rule {rule!r}{reason}"
        if self.deny_only or decision.action == "allow":
            return None

        prompt = self.policy.question_for(tool_name, arguments, decision.reason)
        if self.unattended:
            await emit(AUTO_DECISION, {"kind": "approval", "tool": tool_name, "decision": "allow", "rule": "unattended"})
            return None
        if not await self._ask(approvals, tool_name, arguments, prompt, tool_call, sink=sink, emit=emit):
            return "tool call denied by user"
        if tool_call is not None:
            self._answered[tool_call.id] = None
            while len(self._answered) > _MAX_ANSWERED:
                self._answered.pop(next(iter(self._answered)))
        return None

    async def after_run(self, *, result: Any = None, **_: Any) -> None:
        if result is None or not result.approvals:
            self._answered.clear()

    async def approve(self, call: ToolCall, *, sink: EventSink, emit: Any) -> bool:
        """Answer for a tool that declares ``requires_approval``; ``before_tool`` has already run."""
        approvals = self.approvals or ApprovalConfig()
        if call.id in self._answered:
            return True
        decision = self.policy.evaluate(approvals, call.name, call.arguments, session_rules=self.session_rules)
        if decision.action == "allow" and decision.rule:
            return True
        prompt = self.policy.question_for(call.name, call.arguments, decision.reason)
        return await self._ask(approvals, call.name, call.arguments, prompt, call, sink=sink, emit=emit)

    async def _ask(
        self,
        approvals: ApprovalConfig,
        tool_name: str,
        arguments: Dict[str, Any],
        prompt: str,
        tool_call: Optional[ToolCall],
        *,
        sink: Optional[EventSink],
        emit: Any,
    ) -> bool:
        ask_on = sink or self.plane
        answer = await ask_on.interaction.request_user_input(
            question=prompt,
            choices=APPROVAL_CHOICES,
            default=ALLOW_ONCE,
            kind="approval",
            metadata=approval_metadata(tool_name, arguments, prompt, tool_call.id if tool_call is not None else ""),
            emit=emit,
        )
        allowed, promote = self.policy.interpret(approvals, answer)
        if answer.strip().lower() == ALLOW_SESSION.lower():
            scoped = session_rule_for(tool_name, arguments, self.policy.workspace)
            if scoped is not None:
                self.session_rules.append(scoped)
        if promote:
            await self.set_mode("always_allow", emit=emit)
        return allowed

    async def set_mode(self, mode: str, *, persist: bool = False, emit: Any = None) -> None:
        current = self.approvals or ApprovalConfig()
        self.approvals = ApprovalConfig.model_validate({**current.model_dump(), "mode": mode})
        if persist:
            config = ensure_spawn_settings(self.policy.workspace)
            ensure_spawn_settings(
                self.policy.workspace,
                config=config.model_copy(update={"approvals": self.approvals}),
            )
        await (emit or self.plane.emit)("config_changed", {"approvals": {"mode": mode}})


def _display_rule(raw_patterns: Sequence[str], rule_label: str) -> str:
    for pattern in raw_patterns:
        if parse_rule_string(pattern, "deny").label() == rule_label:
            return pattern
    return rule_label


__all__ = [
    "ALLOW_ALWAYS",
    "ALLOW_ONCE",
    "ALLOW_SESSION",
    "APPROVAL_CHOICES",
    "AUTO_DECISION",
    "ApprovalAddon",
    "ApprovalPolicy",
    "approval_metadata",
    "DENY",
    "matching_rule",
    "mcp_target",
]
