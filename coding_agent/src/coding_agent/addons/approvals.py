"""Product approval rules, independent of the TUI.

The harness calls ``Addon.before_tool`` before running a tool. This add-on
implements symphony-code policy: durable deny/allow rules, which tools need
a prompt, how answers map to allow/deny, and that children do not inherit
the gate (except the deny rules in unattended runs). The TUI only renders the
question and returns the answer. Unattended runs never prompt: each decision a
human would have made is emitted as an ``auto_decision`` event instead.
"""

from __future__ import annotations

import json
import os
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Any, Dict, Optional, Sequence, Union

from coding_agent.config.config import ApprovalConfig, ensure_spawn_settings
from core_harness import Addon, EventSink, ToolCall

ALLOW_ONCE = "Allow once"
ALLOW_ALWAYS = "Always allow"
DENY = "Deny"
APPROVAL_CHOICES = (ALLOW_ONCE, ALLOW_ALWAYS, DENY)
SINGLE_USE_CHOICES = (ALLOW_ONCE, DENY)
CONTAINED_TOOLS = frozenset({"bash", "write_file", "patch"})
AUTO_DECISION = "auto_decision"
RULE_SUBJECTS = {
    "bash": "command", "write_file": "path", "patch": "path", "generate_image": "path",
    "web_search": "query",
}


def mcp_target(arguments: Dict[str, Any]) -> str:
    """``<server>/<tool>`` for an ``mcp`` call, else ``""`` (list and describe change nothing)."""
    if str(arguments.get("action") or "").strip() != "call":
        return ""
    server = str(arguments.get("server") or "").strip()
    tool = str(arguments.get("tool") or "").strip()
    return f"{server}/{tool}" if server and tool else ""


def rule_subjects(tool_name: str, arguments: Dict[str, Any], workspace: Path) -> set[str]:
    """The bash command, ``web_search:<query>``, ``mcp:<server>/<tool>``, or a path normalized so ``../`` and symlinks cannot dodge a rule."""
    if tool_name == "mcp":
        target = mcp_target(arguments)
        return {f"mcp:{target}"} if target else set()
    field = RULE_SUBJECTS.get(tool_name)
    raw = str(arguments.get(field) or "").strip() if field else ""
    if not raw or field == "command":
        return {raw} if raw else set()
    if field == "query":
        # Prefixed so a bash rule such as ``git *`` cannot allow a search.
        return {f"{tool_name}:{raw}"}
    joined = os.path.join(workspace, os.path.expanduser(raw))
    absolute, resolved = os.path.normpath(joined), str(Path(joined).resolve())
    return {absolute, resolved, os.path.relpath(absolute, workspace)}


def matching_rule(
    patterns: Sequence[str], tool_name: str, arguments: Dict[str, Any], workspace: Path
) -> Optional[str]:
    """First pattern matching the bash command, the prefixed query, or any normalized form of the path."""
    subjects = rule_subjects(tool_name, arguments, workspace)
    return next((p for p in patterns if any(fnmatchcase(s, p) for s in subjects)), None)


def approval_metadata(tool_name: str, arguments: Dict[str, Any], question: str, call_id: str) -> Dict[str, Any]:
    """What an approval card shows: the subject, the question and the size of the write."""
    field = RULE_SUBJECTS.get(tool_name)
    target = str(arguments.get(field) or "").strip() if field else ""
    if tool_name == "mcp":
        target = mcp_target(arguments)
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
    """Path-aware rules. Callers pass the current ``ApprovalConfig``."""

    choices: tuple[str, ...] = APPROVAL_CHOICES
    gates_children = False

    def __init__(self, workspace: Union[str, Path]) -> None:
        self.workspace = Path(workspace).expanduser().resolve()

    def prompt_for(
        self,
        config: ApprovalConfig,
        tool_name: str,
        arguments: Dict[str, Any],
    ) -> str:
        """Return the question to ask, or ``""`` if the call is allowed.

        Deny rules are not a prompt; ``ApprovalAddon`` checks them first.
        """
        if config.mode == "always_allow" or matching_rule(config.allow, tool_name, arguments, self.workspace):
            return ""
        if tool_name == "bash" and config.require_for_bash:
            command = str(arguments.get("command") or "").strip()
            return f"Allow bash command once?\n`{command}`"
        if tool_name == "web_search" and config.require_for_web_search:
            query = str(arguments.get("query") or "").strip()
            return f"Allow web search once?\n`{query}`"
        if tool_name == "mcp" and config.require_for_mcp:
            target = mcp_target(arguments)
            if not target:
                return ""
            preview = json.dumps(arguments.get("arguments") or {}, ensure_ascii=False)
            if len(preview) > 400:
                preview = preview[:399] + "…"
            return f"Allow MCP tool call once?\n{target}\n{preview}"
        if tool_name in {"write_file", "generate_image"}:
            path = str(arguments.get("path") or "").strip()
            if config.require_for_overwrite and path and self._exists(path):
                return f"Overwrite existing file `{path}`?"
            return ""
        if tool_name == "patch" and config.require_for_broad_patch:
            path = str(arguments.get("path") or "").strip()
            old = str(arguments.get("old_str") or arguments.get("old_string") or "")
            replace_all = bool(arguments.get("replace_all"))
            if replace_all or len(old) > config.broad_patch_chars:
                kind = "global" if replace_all else "large"
                return f"Apply a {kind} patch to `{path}`?"
        return ""

    def interpret(
        self,
        config: ApprovalConfig,
        answer: str,
    ) -> tuple[bool, bool]:
        """Map a UI answer to ``(allowed, promote_to_always_allow)``."""
        if config.mode == "always_allow":
            return True, False
        normalized = answer.strip().lower()
        if normalized == ALLOW_ALWAYS.lower():
            return True, True
        return normalized in config.allow_answers, False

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


class SandboxApprovalPolicy(ApprovalPolicy):
    choices = SINGLE_USE_CHOICES
    gates_children = True

    def prompt_for(self, config: ApprovalConfig, tool_name: str, arguments: Dict[str, Any]) -> str:
        if tool_name in CONTAINED_TOOLS:
            return ""
        return super().prompt_for(_asking(config), tool_name, arguments)

    def interpret(self, config: ApprovalConfig, answer: str) -> tuple[bool, bool]:
        allowed, _ = super().interpret(_asking(config), answer)
        return allowed, False


def _asking(config: ApprovalConfig) -> ApprovalConfig:
    return config.model_copy(update={"mode": "ask", "require_for_mcp": True})


class ApprovalAddon(Addon):
    """Gate tools through deny rules, then :class:`ApprovalPolicy` prompts.

    The live approval state is ``approvals`` on this add-on, the same for
    every client. ``set_mode`` changes it and reports ``config_changed``.

    Deny rules apply in every mode. ``fork_for_child`` returns ``None`` so
    spawned children skip this gate, except in unattended runs where children
    get a deny-only fork. That is product policy, documented in ``SECURITY.md``.
    """

    name = "approval"

    def __init__(
        self,
        workspace: Union[str, Path],
        plane: EventSink,
        *,
        approvals: Optional[ApprovalConfig] = None,
        unattended: bool = False,
        deny_only: bool = False,
        policy: Optional[ApprovalPolicy] = None,
    ) -> None:
        self.policy = policy or ApprovalPolicy(workspace)
        self.plane = plane
        self.approvals = approvals
        self.unattended = unattended
        self.deny_only = deny_only

    def fork_for_child(self, parent_harness: Any) -> Optional["ApprovalAddon"]:
        del parent_harness
        if self.policy.gates_children:
            return ApprovalAddon(
                self.policy.workspace, self.plane,
                approvals=self.approvals, unattended=self.unattended, policy=self.policy,
            )
        if not self.unattended:
            return None
        return ApprovalAddon(
            self.policy.workspace, self.plane,
            approvals=self.approvals, unattended=True, deny_only=True,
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
        rule = matching_rule(approvals.deny, tool_name, arguments, self.policy.workspace)
        if rule:
            await emit(AUTO_DECISION, {"kind": "approval", "tool": tool_name, "decision": "deny", "rule": rule})
            return f"tool call denied by rule {rule!r}"
        if self.unattended and tool_name == "ask_user":
            await emit(AUTO_DECISION, {"kind": "ask_user", "question": str(arguments.get("question") or "")})
        if self.deny_only:
            return None
        prompt = self.policy.prompt_for(approvals, tool_name, arguments)
        if not prompt:
            return None
        if self.unattended:
            await emit(AUTO_DECISION, {"kind": "approval", "tool": tool_name, "decision": "allow", "rule": "unattended"})
            return None
        ask_on = sink or self.plane
        answer = await ask_on.interaction.request_user_input(
            question=prompt,
            choices=self.policy.choices,
            default=ALLOW_ONCE,
            kind="approval",
            metadata=approval_metadata(tool_name, arguments, prompt, tool_call.id if tool_call is not None else ""),
            # The harness emit journals the question, so history keeps target, detail and bytes.
            emit=emit,
        )
        allowed, promote = self.policy.interpret(approvals, answer)
        if promote:
            await self.set_mode("always_allow", emit=emit)
        if not allowed:
            return "tool call denied by user"
        return None

    async def set_mode(self, mode: str, *, persist: bool = False, emit: Any = None) -> None:
        """Change the approval mode for this agent and tell every client.

        ``persist`` also writes it to the workspace settings.
        """
        current = self.approvals or ApprovalConfig()
        self.approvals = ApprovalConfig.model_validate({**current.model_dump(), "mode": mode})
        if persist:
            config = ensure_spawn_settings(self.policy.workspace)
            ensure_spawn_settings(
                self.policy.workspace,
                config=config.model_copy(update={"approvals": self.approvals}),
            )
        await (emit or self.plane.emit)("config_changed", {"approvals": {"mode": mode}})


__all__ = [
    "ALLOW_ALWAYS",
    "ALLOW_ONCE",
    "APPROVAL_CHOICES",
    "SINGLE_USE_CHOICES",
    "SandboxApprovalPolicy",
    "AUTO_DECISION",
    "ApprovalAddon",
    "ApprovalPolicy",
    "approval_metadata",
    "DENY",
    "matching_rule",
    "mcp_target",
]
