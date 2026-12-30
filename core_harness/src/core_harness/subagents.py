from __future__ import annotations

import json
import uuid
from typing import TYPE_CHECKING, Any, Callable, Dict, List, Optional, Sequence

from core_ai.content import text_from_content
from core_ai.registry import ModelRegistry
from core_ai.types import Content, Message

from core_harness.addons import Addon
from core_harness.children import (
    STALL_POLL_SECONDS,
    STALL_SECONDS,
    ChildConfig,
    ChildIdentity,
    ChildTask,
    announce_child,
    continue_child,
    report_child,
    run_child,
    start_child,
)
from core_harness.tools import Tool, current_tool_call_id
from core_harness.types import HarnessResult, ToolResult

if TYPE_CHECKING:
    from core_harness.loop import CoreHarness

__all__ = [
    "ChildConfig", "ChildIdentity", "ChildTask", "STALL_POLL_SECONDS", "STALL_SECONDS", "SubagentAddon",
    "announce_child", "continue_child", "report_child", "run_child", "start_child",
]

_NON_CHAT_MODELS = ("image", "realtime", "embed", "tts", "transcri")

_SPAWN_PARAMETERS = {
    "type": "object",
    "properties": {
        "profile": {"type": "string", "description": "Optional named child profile, if supported by the host. "
                                                     "A profile can set the child's role instructions and model."},
        "background": {"type": "boolean",
                       "description": "true: return a child_id at once and deliver the result in a later turn. "
                                      "false: wait and return the child's final reply in this call."},
        "prompt": {"type": "string", "description": "The complete, self-contained task. The child does not see "
                                                    "your conversation: include the goal, relevant paths and "
                                                    "facts, constraints, and what to return."},
        "label": {"type": "string", "description": "Short name shown in the UI, e.g. 'inspect auth'."},
        "model_id": {"type": "string", "description": "Optional provider:model ID. Leave empty to inherit the "
                                                      "parent model, or use the named profile's model."},
        "max_turns": {"type": "integer", "description": "Optional turn cap. Omit it and the child runs until "
                                                        "the context window stops it."},
    },
    "required": ["prompt"],
    "additionalProperties": False,
}
_MESSAGE_PARAMETERS = {
    "type": "object",
    "properties": {
        "child_id": {"type": "string", "description": "The child_id returned by spawn_agent. Pass an empty "
                                                      "string to list all children and their status."},
        "message": {"type": "string", "description": "Guidance for a running child, or the follow-up task for "
                                                     "a stopped one. Ignored when listing."},
    },
    "required": ["child_id"],
    "additionalProperties": False,
}


class SubagentAddon(Addon):
    name = "subagent"

    def __init__(self, *, exclude_tools: Sequence[str] = ("spawn_agent", "message_agent"),
                 max_turns: Optional[int] = None, configure: Optional[Callable[..., Optional[ChildConfig]]] = None,
                 background: bool = False) -> None:
        self.exclude_tools = exclude_tools
        self.max_turns = max_turns
        self.configure = configure
        self.background = background

    def attach(self, harness: "CoreHarness") -> None:
        harness.register_tool(self.make_spawn_tool(harness))
        if self.background:
            harness.register_tool(self.make_message_tool(harness))

    def child_addons(self, parent: "CoreHarness", config: ChildConfig) -> List[Addon]:
        if config.addons is not None:
            return list(config.addons)
        if config.addon_factory is not None:
            return list(config.addon_factory(parent))
        return [child for addon in parent.addons if (child := addon.fork_for_child(parent)) is not None]

    def build_child(self, parent: "CoreHarness", identity: ChildIdentity, *, config: ChildConfig) -> "CoreHarness":
        from core_harness.loop import CoreHarness

        allowed = config.tool_names
        tools = [tool for name, tool in parent.tools.items()
                 if name not in self.exclude_tools and tool is not parent.output
                 and (allowed is None or name in allowed)]
        child = CoreHarness(
            registry=parent.registry,
            model_id=config.model_id or parent.model_id,
            system_prompt=config.system_prompt or parent.config.subagent_system_prompt,
            config=parent.config.model_copy(update={
                "max_turns": None if config.max_turns is None else max(1, int(config.max_turns)),
                "max_tool_calls": None, "max_runtime_seconds": None, "max_tokens": None,
                "max_cost_usd": None,
            }),
            reasoning_effort=parent.reasoning_effort,
            model_settings=parent.model_settings and parent.model_settings.model_copy(update={"tool_choice": None}),
            tools=tools,
            sink=identity.sink,
            session_id=identity.agent_id,
            addons=self.child_addons(parent, config),
            agent_id=identity.agent_id,
            parent_id=identity.parent_id,
            spawn_depth=identity.spawn_depth,
        )
        child.budget_parent = parent
        return child

    async def spawn(self, parent: "CoreHarness", prompt: Content, *, label: str = "",
                    config: Optional[ChildConfig] = None, background: bool = False,
                    spawn: Optional[Dict[str, Any]] = None) -> HarnessResult:
        config = config or ChildConfig()
        identity = ChildIdentity(
            agent_id=str(uuid.uuid4()), parent_id=parent.agent_id, spawn_depth=parent.spawn_depth + 1, label=label,
            prompt_text=text_from_content(prompt), sink=config.sink or parent.sink,
            parent_session_id=parent.current_session_id,
            tool_call_id=current_tool_call_id.get(),
        )
        child = self.build_child(parent, identity, config=config)
        if background:
            record = await start_child(parent, child, prompt, identity, is_stallable_tool=config.is_stallable_tool,
                                       spawn=spawn or {"prompt": prompt, "label": label, "model_id": child.model_id,
                                                       "max_turns": config.max_turns})
            return HarnessResult(output_text=json.dumps(record.snapshot()), messages=[])
        return await run_child(parent, child, prompt, identity=identity)

    def child_config(self, *, prompt: str = "", label: str = "", model_id: Optional[str] = None,
                     max_turns: Optional[int] = None, profile: str = "") -> ChildConfig:
        config = ChildConfig(model_id=model_id or None, max_turns=max_turns or None)
        if self.configure is not None:
            override = self.configure(prompt=prompt, label=label, model_id=model_id or None,
                                      max_turns=max_turns or None, **({"profile": profile} if profile else {}))
            if override is not None:
                config = config.merge(override)
        if config.max_turns is None:
            config.max_turns = self.max_turns
        return config

    async def restore(self, parent: "CoreHarness", rows: Sequence[Dict[str, Any]], *, session_id: str,
                      restart: bool) -> None:
        """Rebuild the background subagents in ``rows`` from their own saved conversations.

        One that was running continues when ``restart`` is true. Otherwise it is
        marked ``interrupted`` and the parent is told it can be continued.
        """
        for row in rows:
            if row["child_id"] not in parent.child_tasks:
                await self._restore_child(parent, row, session_id=session_id, restart=restart)

    async def _restore_child(self, parent: "CoreHarness", row: Dict[str, Any], *, session_id: str,
                             restart: bool) -> None:
        spawn = row.get("spawn") or {}
        prompt = spawn.get("prompt") or ""
        config = self.child_config(**spawn)
        identity = ChildIdentity(
            agent_id=row["child_id"], parent_id=parent.agent_id, spawn_depth=parent.spawn_depth + 1,
            label=row.get("label") or "", prompt_text=text_from_content(prompt), sink=config.sink or parent.sink,
            parent_session_id=session_id, tool_call_id=row.get("tool_call_id") or "")
        child = self.build_child(parent, identity, config=config)
        record = ChildTask(
            child.agent_id, parent.agent_id, child.session_id, identity.label, status=row["status"], child=child,
            identity=identity, runs=int(row.get("runs") or 1), is_stallable_tool=config.is_stallable_tool, spawn=spawn)
        record.messages = await child.persistence.load_conversation(session_id=child.session_id)
        parent.child_tasks[record.child_id] = record
        if record.status != "running":
            return
        saved = await child.persistence.load_checkpoint(session_id=child.session_id)
        if saved is not None and saved.status != "running":
            record.status, record.output_text = saved.status, _last_reply(record.messages)
            await report_child(parent, record, _news(record, record.output_text), event="finished",
                               wake=record.status != "cancelled")
        elif restart and saved is not None:
            await continue_child(parent, record, prompt, recover=True)
        elif restart:
            await continue_child(parent, record, prompt)
        else:
            record.status = "interrupted"
            await report_child(parent, record, _news(
                record, "The process running it stopped. Use message_agent to continue it."),
                event="interrupted", wake=False)

    def make_spawn_tool(self, harness: "CoreHarness") -> Tool:
        registry = harness.registry
        models = (
            [model.full_id for provider in registry.namespaces()
             for model in registry.models(provider)
             if not any(token in model.id for token in _NON_CHAT_MODELS)]
            if isinstance(registry, ModelRegistry)
            else []
        )
        model_hint = (" Registered models for configured providers (availability depends on your account): "
                      + ", ".join(models) + ".") if models else ""

        async def spawn_agent(prompt: str, label: str = "", model_id: str = "", max_turns: int = 0,
                              background: bool = self.background, profile: str = "") -> str | ToolResult:
            if profile and self.configure is None:
                return _failed("named child profiles are not supported by this host")
            chosen = {"prompt": prompt, "label": label, "model_id": model_id or None, "max_turns": max_turns or None,
                      **({"profile": profile} if profile else {})}
            result = await self.spawn(harness, prompt, label=label, config=self.child_config(**chosen),
                                      background=background, spawn=chosen)
            if background:
                return result.output_text
            if result.output_text.startswith("error:"):
                return _failed(result.output_text.removeprefix("error:").strip())
            return f"Subagent {label.strip() or 'child'} completed.\n\n{result.output_text}"

        return Tool(spawn_agent, name="spawn_agent", parameters=_SPAWN_PARAMETERS, parallel=True, description=(
            "Delegate one well-scoped subtask to a child agent with its own context window and tools. "
            "Use it for independent work that would flood your context, such as broad research, a review, or a "
            "separate change; spawn several in one turn to run them in parallel. Do not use it for a quick "
            "lookup or edit you can do directly. The child sees only prompt, so make it self-contained, and "
            "its final reply is all you get back. A "
            "background call returns a child_id immediately and its result arrives later; do not poll. Use "
            f"profile for a named role when the host supports it. Background defaults to {self.background}. "
            "Choose a suitable model_id from the registered models, or leave it empty to inherit your model. "
            "Children cannot spawn further agents." + model_hint))

    def make_message_tool(self, harness: "CoreHarness") -> Tool:
        async def message_agent(child_id: str, message: str = "") -> str | ToolResult:
            if not child_id:
                return json.dumps([record.snapshot() for record in harness.child_tasks.values()])
            record = harness.child_tasks.get(child_id)
            if record is None:
                return _failed("unknown child")
            if not message.strip():
                return _failed("message cannot be empty")
            if record.task is not None and not record.task.done():
                if not record.child.running and not record.queued:
                    return _failed("child is not accepting input")
                await record.child.send(message)
                return "Message queued"
            await continue_child(harness, record, message)
            return "Child continued"

        return Tool(message_agent, name="message_agent", parameters=_MESSAGE_PARAMETERS, description=(
            "Talk to a child agent started with spawn_agent. Send guidance or a correction to a running child, "
            "or give a stopped child a follow-up task so it keeps its context instead of starting over. This also "
            "continues a child that failed, was cancelled or was interrupted. Pass an empty child_id to list "
            "children as JSON with their status. Do not poll: results arrive automatically."))


def _failed(message: str) -> ToolResult:
    return ToolResult(status="error", content=message)


def _last_reply(messages: Sequence[Message]) -> str:
    return next((text_from_content(message.content) for message in reversed(messages)
                 if message.role == "assistant" and message.content), "")


def _news(record: ChildTask, text: str) -> str:
    return f"Subagent {record.label} ({record.child_id}) {record.status}.\n{text}"
