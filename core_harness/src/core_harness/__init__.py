"""core_harness: a product-agnostic agent loop over ``core_ai`` models.

Modules: ``types`` (config, calls, events, ops, errors, ``Tool``), ``events``
(sink and human questions), ``context`` (tokens and compaction), ``addons``
(hooks, persistence), ``inbox`` (session inbox and wakeups), ``harness`` (the
run loop), ``subagents`` and ``extensions`` (user addons). Everything public is
importable from here.
"""

from core_harness.addons import (Addon, Checkpoint, CheckpointStatus, CompactionAddon, NullPersistence, Persistence,
                                 PersistenceAddon, compaction_from_config)
from core_harness.context import (CLEARED_TOOL_RESULT_MARK, COMPACTED_CONTEXT_MARK, COMPACTION_CONTINUATION,
                                  Compactor, ContextReport, HarnessState, KeepDropPlan, KeepSystemRecentCompactor,
                                  bound_tool_result, build_context_report, compaction_header, compaction_target,
                                  dropped_turn_facts, estimate_message_tokens, estimate_prompt_tokens,
                                  estimate_text_tokens, normalize_tool_protocol, plan_keep_drop,
                                  summarize_dropped_turns, with_turn_context)
from core_harness.events import (TERMINAL_RUN_EVENTS, EventLog, EventSink, HumanInteraction, InteractionPort,
                                 duration_human, duration_ms, with_ended, with_started)
from core_harness.extensions import (EMPTY_SNAPSHOT, AddonFailure, CommandSpec, ExtensionAPI, ExtensionSnapshot,
                                     dispatch_event, dispose_addons, load_addons)
from core_harness.harness import CoreHarness
from core_harness.inbox import (InboxAddon, InboxConflict, InboxError, InboxItem, InboxOwnershipError, InboxStats,
                                InboxStore, MemoryInboxStore, PutResult, SessionInbox, SessionRunHost,
                                delivered_ids, parse_envelope, render_envelope)
from core_harness.subagents import ChildConfig, ChildIdentity, ChildTask, SubagentAddon
from core_harness.types import (DEFAULT_SUBAGENT_SYSTEM_PROMPT, EVENT_SCHEMA_VERSION, Answer, ControlPlaneEvent,
                                ControlPlaneEventType, HarnessCancelled, HarnessConfig, HarnessLimitExceeded,
                                HarnessResult, Interrupt, Op, PendingToolCall, RunLimits, SettingsSource, Tool,
                                ToolCall, ToolResult, UsageTotals, UserInput, current_tool_call_id,
                                load_harness_config, resolve_harness_config)

__all__ = [
    "Addon", "AddonFailure", "Answer", "CLEARED_TOOL_RESULT_MARK", "COMPACTED_CONTEXT_MARK", "COMPACTION_CONTINUATION",
    "Checkpoint", "CheckpointStatus", "ChildConfig", "ChildIdentity", "ChildTask", "CommandSpec", "CompactionAddon",
    "Compactor", "ContextReport", "ControlPlaneEvent", "ControlPlaneEventType", "CoreHarness",
    "DEFAULT_SUBAGENT_SYSTEM_PROMPT", "EMPTY_SNAPSHOT", "EVENT_SCHEMA_VERSION", "EventLog", "EventSink", "ExtensionAPI",
    "ExtensionSnapshot", "HarnessCancelled", "HarnessConfig", "HarnessLimitExceeded", "HarnessResult", "HarnessState",
    "HumanInteraction", "InboxAddon", "InboxConflict", "InboxError", "InboxItem", "InboxOwnershipError", "InboxStats",
    "InboxStore", "InteractionPort", "Interrupt", "KeepDropPlan", "KeepSystemRecentCompactor", "MemoryInboxStore",
    "NullPersistence", "Op", "PendingToolCall", "Persistence", "PersistenceAddon", "PutResult", "RunLimits",
    "SessionInbox", "SessionRunHost", "SettingsSource", "SubagentAddon", "TERMINAL_RUN_EVENTS", "Tool", "ToolCall",
    "ToolResult", "UsageTotals", "UserInput", "bound_tool_result", "build_context_report", "compaction_from_config",
    "compaction_header", "compaction_target", "current_tool_call_id", "delivered_ids", "dispatch_event",
    "dispose_addons", "dropped_turn_facts", "duration_human", "duration_ms", "estimate_message_tokens",
    "estimate_prompt_tokens", "estimate_text_tokens", "load_addons", "load_harness_config", "normalize_tool_protocol",
    "parse_envelope", "plan_keep_drop", "render_envelope", "resolve_harness_config", "summarize_dropped_turns",
    "with_ended", "with_started", "with_turn_context",
]
