// The Symphony protocol frames the reducer renders. controlPlane.ts maps
// core_server's run events to them; sessions, history and models are
// answered over HTTP.

export type ReadyFrame = {
  type: "ready";
  session_id: string;
  model: string;
  workspace: string;
  branch: string;
  client: string;
  protocol_version: number;
  capabilities: string[];
};
export type InputRequestedFrame = {
  type: "input_requested";
  request_id: string;
  question: string;
  choices: string[] | null;
  default?: string | null;
  kind?: string | null;
  metadata?: Record<string, unknown>;
  target?: string;
  detail?: string;
  bytes?: number | null;
};
export type DoneFrame = {
  type: "done";
  status: "completed" | "interrupted" | "errored";
};
export type ErrorFrame = {
  type: "error";
  message: string;
  request_id?: string;
};

export type ArtifactKind = "html" | "csv" | "json" | "image";
export type ArtifactManifest = {
  id: string;
  kind: ArtifactKind;
  title: string;
  created_at: string;
  updated_at: string;
  version: number;
  tool_call_id: string;
  source: string;
  entry: string;
  mime: string;
  sha256: string;
  size: number;
};
export type ArtifactListing = { artifacts: ArtifactManifest[]; base: string };

type Routed = { parent_id?: string; agent_id?: string };
export type ToolArguments = Record<string, unknown> & {
  old_str?: string;
  new_str?: string;
};
export type ToolSummary = {
  lines: number | null;
  matches: number | null;
  added: number | null;
  removed: number | null;
  start_line: number | null;
};
export type SearchHit = { path: string; line: number | null; text: string };
type Spawned = { parent_call_id?: string | null };
type ToolPayload = Routed & Spawned & {
  tool_call_id: string;
  call_id?: string;
  started_at?: number;
  duration_ms?: number;
  exit_code?: number | null;
  summary?: ToolSummary | null;
  search_results?: SearchHit[] | null;
  tool_name?: string;
  arguments?: ToolArguments;
  status?: "success" | "error" | "cancelled" | "timeout";
  result?: string;
};
type AgentPayload = Routed & Spawned & {
  child_id: string;
  tool_call_id?: string;
  label?: string;
  prompt?: string;
  output_text?: string;
};
export type StdioEvent =
  | { event: "plugin_event"; payload: Routed & { plugin: string; topic: string; data: Record<string, unknown> } }
  | {
      event: "run_started";
      payload: Routed & { prompt?: string; model_id?: string };
    }
  | { event: "text_delta"; payload: Routed & { delta: string } }
  | { event: "reasoning_delta"; payload: Routed & { delta: string } }
  | { event: "reasoning_completed"; payload: Routed }
  | {
      event: "usage";
      payload: Routed & {
        cumulative_tokens: number;
        estimated?: boolean;
        prompt_tokens?: number;
        completion_tokens?: number;
        reasoning_tokens?: number;
        total_tokens?: number;
      };
    }
  | {
      event: "context";
      payload: Routed & { tokens_used: number; context_limit: number | null };
    }
  | {
      event: "tool_execution_started" | "tool_execution_completed";
      payload: ToolPayload;
    }
  | {
      event: "tool_execution_output";
      payload: Spawned & {
        tool_call_id: string;
        delta: string;
        stream?: "stdout" | "stderr";
      };
    }
  | {
      event: "subagent_step";
      payload: Routed & Spawned & { turn?: number; started_at?: number };
    }
  | {
      event: "agent_spawned" | "agent_completed" | "agent_failed";
      payload: AgentPayload;
    }
  | { event: "run_summary"; payload: Routed & { kind?: string; label?: string; summary?: string } }
  | { event: "question_asked"; payload: Routed & { request_id: string } }
  | {
      event: "artifact_created" | "artifact_updated";
      payload: Routed & ArtifactManifest & { path: string };
    }
  | { event: "artifact_deleted"; payload: Routed & { id: string } };
export type EventFrame = { type: "event" } & StdioEvent;
export type Frame =
  ReadyFrame | InputRequestedFrame | DoneFrame | ErrorFrame | EventFrame;

const FRAME_TYPES = new Set([
  "ready",
  "input_requested",
  "done",
  "error",
  "event",
]);
const isObject = (value: unknown): value is Record<string, unknown> =>
  !!value && typeof value === "object" && !Array.isArray(value);
const EVENTS = new Set<string>([
  "run_started",
  "run_summary",
  "text_delta",
  "reasoning_delta",
  "reasoning_completed",
  "usage",
  "context",
  "tool_execution_started",
  "tool_execution_completed",
  "plugin_event",
  "tool_execution_output",
  "subagent_step",
  "agent_spawned",
  "agent_completed",
  "agent_failed",
  "question_asked",
  "artifact_created",
  "artifact_updated",
  "artifact_deleted",
]);

export function parseFrame(value: unknown): Frame | null {
  if (!isObject(value) || typeof value.type !== "string") return null;
  if (!FRAME_TYPES.has(value.type)) return null;
  if (value.type === "event")
    return typeof value.event === "string" &&
      EVENTS.has(value.event) &&
      isObject(value.payload)
      ? (value as EventFrame)
      : null;
  return value as Frame;
}

export type SessionSummary = {
  session_id: string;
  handle: string;
  updated_at: string;
  message_count: number;
  first_message: string;
  client: string;
  active: boolean;
};
export type ToolCall = {
  id: string;
  type: "function";
  function: { name: string; arguments: string };
};
export type HistoryMessage = {
  role: "system" | "user" | "assistant" | "tool";
  content: string | Record<string, unknown>[] | null;
  tool_call_id?: string;
  tool_calls?: ToolCall[] | null;
};
export type JournalEvent = [string, Record<string, unknown>];
export type SessionHistory = {
  messages: HistoryMessage[];
  events: JournalEvent[];
  children: Record<string, unknown>[];
};
export type SlashCommand = {
  name: string;
  description: string;
  inputHint: string | null;
  options: { value: string; label: string; description: string }[];
};
export type Workspace = {
  path: string;
  display: string;
  name: string;
  branch: string;
};
