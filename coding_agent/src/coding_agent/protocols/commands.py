"""Slash commands shared by external managers and the Symphony TUI catalog."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any, Sequence

from coding_agent.addons.manager.report import addons_report
from coding_agent.addons.persistence.files import publish, safe_path
from coding_agent.addons.persistence.jsonl import JsonlPersistence
from coding_agent.commands.catalog import (
    DEFAULT_EFFORT,
    EFFORT_CATALOG,
    EFFORTS,
    SLASH_COMMANDS,
    SlashCommand,
    supported_effort,
)
from coding_agent.commands.extension_slash import COMMANDS, run_extension_slash
from coding_agent.commands.installed import installed_report
from coding_agent.commands.performance import RunPerformance
from coding_agent.config.config import ensure_spawn_settings
from coding_agent.config.paths import symphony_dir
from coding_agent.config.personalities import load_personalities


def catalog(
    workspace: Path | None = None,
    extra: Sequence[SlashCommand] = (),
) -> list[dict[str, Any]]:
    """Built-in commands plus ``extra`` (the live agent's user-addon commands)."""
    choices = {
        "personality": [
            {"value": item.id, "label": item.name, "description": item.description or ""}
            for item in load_personalities()
        ],
        "effort": [{"value": item.id, "label": item.label, "description": item.description} for item in EFFORT_CATALOG],
    }
    descriptions = {
        "provider": "Show provider setup instructions",
        "clear": "Show how to clear the transcript in Zeron",
        "quit": "Show how to exit Zeron",
        "dashboard": "List active Symphony agents",
        "reload": "Reload configuration, skills, plugins, user addons, and MCP servers",
    }
    return [
        {"name": item.name, "description": descriptions.get(item.name, item.description),
         "inputHint": item.argument, "options": choices.get(item.name, [])}
        for item in (*SLASH_COMMANDS, *extra)
    ]


def slash_command(agent: Any, prompt: str) -> str | None:
    """``prompt`` without leading space when it names one of the agent's slash commands, else None.

    Such a prompt runs through :func:`execute` instead of the model.
    """
    stripped = prompt.lstrip()
    parts = stripped[1:].split(None, 1) if stripped.startswith("/") else []
    name = parts[0].lower() if parts else ""
    names = {item["name"].lower() for item in catalog(extra=agent.user_addons.surface.slash_commands)}
    return stripped if name in names else None


def apply_effort(agent: Any, effort: str) -> None:
    """Set the harness's reasoning effort for the next turn; ``default`` clears it."""
    accepted = supported_effort(agent.harness.model_id, effort)
    if accepted is None and effort != DEFAULT_EFFORT:
        raise ValueError(f"Unsupported reasoning effort: {effort}")
    agent.harness.reasoning_effort = accepted


def _state_path(agent: Any) -> Path | None:
    """The session's ``state.json`` (saved effort); ``None`` for a store that keeps nothing on disk."""
    try:
        store = agent.persistence
    except AttributeError:
        return None
    if not isinstance(store, JsonlPersistence):
        return None
    try:
        return safe_path(store.session_dir(agent.session_id), "state.json")
    except ValueError:
        return None


def load_state(agent: Any) -> None:
    path = _state_path(agent)
    if path is None or not path.exists():
        return
    effort = json.loads(path.read_text(encoding="utf-8")).get("effort")
    if effort in EFFORTS:
        agent.harness.reasoning_effort = None if effort == "default" else effort


def save_state(agent: Any, **changes: str) -> None:
    path = _state_path(agent)
    if path is None:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    publish(path, (json.dumps({**data, **changes}, indent=2) + "\n").encode("utf-8"))


def _git_diff(workspace: Path) -> str:
    result = subprocess.run(
        ["git", "diff", "--stat", "HEAD"], cwd=workspace, capture_output=True,
        text=True, timeout=10, check=False,
    )
    return result.stdout.strip() or result.stderr.strip() or "No changes in tracked files."


async def execute(agent: Any, value: str) -> str:
    """Execute a command without sending it to a model."""
    parts = value.strip()[1:].split(None, 1)
    command = parts[0].lower() if parts else ""
    argument = parts[1].strip() if len(parts) > 1 else ""
    if command in {"help"}:
        commands = (*SLASH_COMMANDS, *agent.user_addons.surface.slash_commands)
        return "\n".join(f"{item.usage} — {item.description}" for item in commands)
    if command == "status":
        return (
            f"Model: {agent.harness.model_id}\nSession: {agent.session_id}\n"
            f"Personality: {agent.config.personality}\n"
            f"Effort: {agent.harness.reasoning_effort or 'default'}"
        )
    if command == "perf":
        performance = RunPerformance()
        store = agent.persistence
        if isinstance(store, JsonlPersistence):
            for event, payload in await store.load_events(session_id=agent.session_id):
                performance.observe(event, payload)
        return performance.report(agent.session_id)
    if command == "session":
        from coding_agent.addons.sessions import session_report

        return await session_report(agent)
    if command == "context":
        report = await agent.context_report()
        return str(report)
    if command == "compact":
        before, after = await agent.compact_conversation()
        return f"Compacted conversation: {before} → {after} messages."
    if command == "effort":
        if not argument:
            return f"Current effort: {agent.harness.reasoning_effort or 'default'}. Options: {', '.join(EFFORTS)}."
        if argument.lower() not in EFFORTS:
            return f"Unknown effort. Options: {', '.join(EFFORTS)}."
        agent.harness.reasoning_effort = None if argument.lower() == "default" else argument.lower()
        save_state(agent, effort=argument.lower())
        return f"Reasoning effort: {argument.lower()}."
    if command == "personality":
        choices = {item.id: item for item in load_personalities()}
        if not argument:
            return f"Current: {agent.config.personality}. Options: {', '.join(choices)}."
        if argument not in choices:
            return f"Unknown personality: {argument}. Options: {', '.join(choices)}."
        agent.config = ensure_spawn_settings(agent.workspace, overrides={"personality": argument})
        agent.apply_system_prompt()
        return f"Personality: {choices[argument].name}."
    if command == "model":
        models = [item.full_id for item in agent.registry.models() if item.provider in agent.registry.namespaces()]
        if argument:
            return "Select the model in Zeron's model picker; it controls the model for this chat."
        return f"Current model: {agent.harness.model_id}\nAvailable: {', '.join(models)}"
    if command == "learning":
        try:
            store = agent.learning_store
        except AttributeError:
            store = None
        if store is None:
            from coding_agent.addons.learning.store import LearningStore

            # Lightweight protocol hosts/tests may not expose the agent's store.
            store = LearningStore(agent.workspace)
        return store.to_markdown()
    if command == "mcp":
        from coding_agent.mcp_client.commands import run_mcp_command

        return await run_mcp_command(agent.mcp, argument, reload=agent.reload_mcp)
    if command in {"installed", "extensions"}:
        return installed_report(agent.skills, agent.plugins, agent.config.skills.max_context_tokens)
    if command in COMMANDS:
        outcome = await run_extension_slash(command, argument, agent.workspace, agent)
        if not outcome.ok:
            raise ValueError(outcome.text)
        return outcome.text
    if command == "diff":
        return _git_diff(agent.workspace)
    if command == "dashboard":
        root = symphony_dir() / "active"
        entries = sorted(root.iterdir()) if root.exists() else []
        return "\n".join(path.name for path in entries) or "No active agents."
    if command == "reload":
        from coding_agent.config.credentials import load_provider_env

        load_provider_env(agent.workspace, reload=True)
        agent.config = ensure_spawn_settings(agent.workspace)
        agent.discover_extensions()
        agent.apply_system_prompt()
        addons = agent.reload_user_addons()
        mcp = await agent.reload_mcp()
        return (
            "Reloaded Symphony configuration and environment for this session.\n"
            f"Addons: {addons}\n{mcp}"
        )
    if command == "addons":
        return addons_report(agent.user_addons.surface, agent.user_addons.hook_failures)
    if command == "provider":
        return "Configure a provider with its API key in Symphony's environment, then use /model."
    if command == "new":
        return "Use Zeron's /zeron:new to open a fresh conversation."
    if command == "clear":
        return "Use Zeron's conversation controls to clear the visible transcript."
    if command == "quit":
        return "Close the Zeron window to exit."
    reply = await agent.user_addons.run_command(command, argument)
    if reply is not None:
        return reply
    raise ValueError(f"Unknown command: /{command}. Type /help to see commands.")
