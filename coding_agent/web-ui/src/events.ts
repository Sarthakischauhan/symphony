// Translate Symphony protocol frames and journals into @sarchauhan/chat messages.
// Backend-specific mappings stay outside the published, backend-neutral SDK.
import {
  normalizeAgentParts,
  type AgentDataPart,
  type AgentPart,
  type AgentToolPart,
} from "@sarchauhan/protocol";
import type {
  EventFrame,
  Frame,
  InputRequestedFrame,
  SearchHit,
  SessionHistory,
  ToolArguments,
  ToolSummary,
} from "./frames";

export type Row = {
  id: string;
  role: "user" | "assistant";
  parts: AgentPart[];
  recap?: { label: string; summary: string };
};
export type SubagentData = {
  id: string;
  title: string;
  task?: string;
  state: "running" | "completed" | "failed";
  messages: Row[];
  label?: string;
  callId?: string;
  step?: number;
};
export type ToolFacts = {
  status?: string;
  result?: string;
  started_at?: number;
  duration_ms?: number;
  exit_code?: number | null;
  summary?: ToolSummary | null;
  search_results?: SearchHit[] | null;
};
export type TerminalChunk = { stream: "stdout" | "stderr"; text: string };
type RunMeta = {
  summary?: ToolSummary;
  startedAt?: string;
  durationMs?: number;
  exitCode?: number;
  chunks?: TerminalChunk[];
};
const isRecord = (value: unknown): value is Record<string, unknown> =>
  !!value && typeof value === "object" && !Array.isArray(value);
const startedAt = (value: number | undefined) =>
  typeof value === "number" ? new Date(value * 1000).toISOString() : undefined;

function runMeta(p: ToolFacts, chunks?: TerminalChunk[]): RunMeta {
  const meta: RunMeta = {};
  if (p.summary) meta.summary = p.summary;
  const started = startedAt(p.started_at);
  if (started) meta.startedAt = started;
  if (typeof p.duration_ms === "number") meta.durationMs = p.duration_ms;
  if (typeof p.exit_code === "number") meta.exitCode = p.exit_code;
  if (chunks?.length) meta.chunks = chunks;
  return meta;
}
const countOrNull = (value: unknown): value is number | null =>
  value === null || typeof value === "number";
export const isToolSummary = (value: unknown): value is ToolSummary =>
  isRecord(value) &&
  countOrNull(value.lines) &&
  countOrNull(value.matches) &&
  countOrNull(value.added) &&
  countOrNull(value.removed) &&
  countOrNull(value.start_line);
export const isTerminalChunk = (value: unknown): value is TerminalChunk =>
  isRecord(value) &&
  (value.stream === "stdout" || value.stream === "stderr") &&
  typeof value.text === "string";
const terminalChunks = (value: unknown): TerminalChunk[] | undefined =>
  Array.isArray(value) ? value.filter(isTerminalChunk) : undefined;
const metaOf = (output: unknown): RunMeta =>
  isRecord(output)
    ? {
        summary: isToolSummary(output.summary) ? output.summary : undefined,
        startedAt: typeof output.startedAt === "string" ? output.startedAt : undefined,
        durationMs: typeof output.durationMs === "number" ? output.durationMs : undefined,
        exitCode: typeof output.exitCode === "number" ? output.exitCode : undefined,
        chunks: terminalChunks(output.chunks),
      }
    : {};

function finish(tool: AgentToolPart, p: ToolFacts) {
  const value = p.result;
  const failed = p.status !== undefined && p.status !== "success";
  const rendered = failed
    ? value
    : widgetOutput(tool, value, p.search_results, p.summary?.start_line ?? null);
  const meta = { ...metaOf(tool.output), ...runMeta(p) };
  tool.state = failed ? "output-error" : "output-available";
  tool.output = withMeta(rendered, meta);
  if (failed && typeof value === "string" && tool.toolName !== "bash")
    tool.errorText = value;
}
const subagentTitle = (data: SubagentData) =>
  data.step ? `${data.label || "Subagent"} · step ${data.step}` : data.label || "Subagent";
export type UsageData = { total_tokens: number };
export type ContextData = { current_tokens: number; context_window: number };
export type ContextGauge = { used: number; limit: number | null };
export type UsageBreakdown = { input?: number; output?: number; reasoning?: number };
export type State = {
  widgets?: Record<string, { jpeg?: string; title: string; message: string; detail: string; busy: boolean; warning: boolean }>;
  rows: Row[];
  pending: Record<string, InputRequestedFrame>;
  busy: boolean;
  error: string;
  model: string;
  context: ContextGauge | null;
  usage: UsageBreakdown | null;
};
export const initial = (): State => ({
  rows: [],
  pending: {},
  busy: false,
  error: "",
  model: "",
  context: null,
  usage: null,
});
const count = (value: unknown) =>
  typeof value === "number" && Number.isFinite(value) && value >= 0 ? value : undefined;
export function contextOf(payload: Record<string, unknown>): ContextGauge | null {
  const used = count(payload.tokens_used);
  if (used === undefined) return null;
  const limit = count(payload.context_limit);
  return { used, limit: limit ? limit : null };
}
export function usageOf(payload: Record<string, unknown>): UsageBreakdown {
  const out: UsageBreakdown = {};
  const input = count(payload.prompt_tokens),
    output = count(payload.completion_tokens),
    reasoning = count(payload.reasoning_tokens);
  if (input !== undefined) out.input = input;
  if (output !== undefined) out.output = output;
  if (reasoning !== undefined) out.reasoning = reasoning;
  return out;
}
type Draft = WeakSet<object>;
function own<T extends object>(d: Draft, value: T): T {
  if (d.has(value)) return value;
  const copy = (Array.isArray(value) ? [...value] : { ...value }) as T;
  d.add(copy);
  return copy;
}
function editRow(d: Draft, rows: Row[], index: number): Row {
  const row = own(d, rows[index]);
  row.parts = own(d, row.parts);
  rows[index] = row;
  return row;
}
function editPart<T extends AgentPart>(d: Draft, row: Row, index: number): T {
  const part = own(d, row.parts[index]) as T;
  row.parts[index] = part;
  return part;
}
function locate(
  rows: Row[],
  test: (part: AgentPart) => boolean,
): [number, number] | undefined {
  for (let r = rows.length - 1; r >= 0; r--) {
    const p = rows[r].parts.findLastIndex(test);
    if (p >= 0) return [r, p];
  }
}
function settle(d: Draft, rows: Row[], index: number) {
  const parts = rows[index]?.parts;
  if (!parts?.some((part) => streams(part) && part.state !== "done")) return;
  const row = editRow(d, rows, index);
  parts.forEach((part, i) => {
    if (streams(part) && part.state !== "done")
      editPart<typeof part>(d, row, i).state = "done";
  });
}
const streams = (part: AgentPart) =>
  part.type === "reasoning" || part.type === "text";
type SubagentCard = AgentDataPart & { data: SubagentData };
const isSubagent = (part: AgentPart): part is SubagentCard =>
  part.type === "data" && part.name === "subagent";
function editSubagent(
  d: Draft,
  rows: Row[],
  test: (data: SubagentData) => boolean,
): SubagentCard | undefined {
  const at = locate(rows, (part) => isSubagent(part) && test(part.data));
  if (!at) return;
  const card = editPart<SubagentCard>(d, editRow(d, rows, at[0]), at[1]);
  card.data = own(d, card.data);
  return card;
}
const isTool = (part: AgentPart): part is AgentToolPart => part.type === "tool";
function show(
  d: Draft,
  row: Row,
  name: "usage" | "context",
  data: UsageData | ContextData,
) {
  const index = row.parts.findIndex(
    (x) => x.type === "data" && x.name === name,
  );
  if (index >= 0) editPart<AgentDataPart>(d, row, index).data = data;
  else row.parts.push({ type: "data", name, data });
}
const toolInput = (args: ToolArguments) => ({
  ...args,
  before: args.old_str,
  after: args.new_str,
});

export function reduce(state: State, frame: Frame, id: number): State {
  const d: Draft = new WeakSet();
  const s = own(d, state);
  switch (frame.type) {
    case "ready":
      if (frame.model) s.model = frame.model;
      return s;
    case "input_requested":
      s.pending = { ...s.pending, [frame.request_id]: frame };
      return s;
    case "done":
      s.rows = own(d, s.rows);
      settle(d, s.rows, s.rows.length - 1);
      s.busy = false;
      s.pending = {};
      return s;
    case "error":
      s.error = frame.message;
      return s;
    case "event":
      return applyEvent(d, s, frame, id);
  }
}

function applyEvent(d: Draft, s: State, frame: EventFrame, id: number): State {
  s.rows = own(d, s.rows);
  if (frame.event === "plugin_event") {
    const { plugin, data } = frame.payload;
    const widget = data?.widget;
    if (typeof plugin !== "string" || !widget || typeof widget !== "object" ||
        !("title" in widget) || typeof widget.title !== "string" ||
        !("message" in widget) || typeof widget.message !== "string") return s;
    const prior = s.widgets?.[plugin];
    s.widgets = { ...s.widgets, [plugin]: {
      title: widget.title, message: widget.message,
      detail: "detail" in widget && typeof widget.detail === "string" ? widget.detail : "",
      busy: "busy" in widget && widget.busy === true,
      warning: "warning" in widget && widget.warning === true,
      jpeg: typeof data.jpeg === "string" && data.jpeg.length <= 350000 ? data.jpeg
        : "clear_image" in widget && widget.clear_image ? undefined : prior?.jpeg,
    } };
    return s;
  }
  if (frame.event === "subagent_step") {
    const card = editSubagent(
      d,
      s.rows,
      (data) => data.id === frame.payload.agent_id,
    );
    if (card) {
      card.data.step = frame.payload.turn;
      card.data.title = subagentTitle(card.data);
    }
    return s;
  }
  if (frame.event === "tool_execution_output") {
    const call = frame.payload.parent_call_id;
    if (call) {
      const card = editSubagent(d, s.rows, (data) => data.callId === call);
      if (card)
        card.data.messages = applyEvent(
          d,
          { ...initial(), rows: card.data.messages },
          { ...frame, payload: { ...frame.payload, parent_call_id: null } },
          id,
        ).rows;
      return s;
    }
    const at = locate(
      s.rows,
      (x) => isTool(x) && x.toolCallId === frame.payload.tool_call_id,
    );
    const found = at && s.rows[at[0]].parts[at[1]];
    if (found && isTool(found) && found.state === "input-available") {
      const tool = editPart<AgentToolPart>(d, editRow(d, s.rows, at[0]), at[1]);
      const prior = metaOf(tool.output);
      const stream = frame.payload.stream === "stderr" ? "stderr" : "stdout";
      const chunks = [...(prior.chunks ?? [])];
      const last = chunks.at(-1);
      if (last?.stream === stream)
        chunks[chunks.length - 1] = {
          stream,
          text: last.text + frame.payload.delta,
        };
      else chunks.push({ stream, text: frame.payload.delta });
      tool.output = withMeta(undefined, { ...prior, chunks });
    }
    return s;
  }
  if (
    frame.event === "tool_execution_started" ||
    frame.event === "tool_execution_completed"
  )
    s.pending = settleQuestions(s.pending, frame.payload.tool_call_id);
  if (frame.event === "context" && !frame.payload.parent_id)
    s.context = contextOf(frame.payload);
  if (frame.event === "usage" && !frame.payload.parent_id)
    s.usage = usageOf(frame.payload);
  if (frame.payload.parent_id) {
    const card = editSubagent(
      d,
      s.rows,
      (data) => data.id === frame.payload.agent_id,
    );
    if (card) {
      const child = applyEvent(
        d,
        { ...initial(), rows: card.data.messages },
        {
          ...frame,
          payload: { ...frame.payload, parent_id: undefined },
        } as EventFrame,
        id,
      );
      card.data.messages = child.rows;
    }
    return s;
  }
  if (frame.event === "run_summary") {
    const { kind, label, summary } = frame.payload;
    if (!s.busy && kind === "turn_recap" && typeof summary === "string" && summary.trim()) {
      s.rows = s.rows.filter((row) => !row.recap);
      s.rows.push({ id: `recap-${id}`, role: "assistant", parts: [], recap: {
        label: typeof label === "string" && label.trim() ? label : "Turn recap",
        summary: summary.trim(),
      } });
    }
    return s;
  }
  if (frame.event === "run_started") {
    settle(d, s.rows, s.rows.length - 1);
    s.widgets = undefined;
    s.busy = true;
    if (frame.payload.prompt)
      s.rows.push({
        id: `u-${id}`,
        role: "user",
        parts: [{ type: "text", text: frame.payload.prompt }],
      });
    return s;
  }
  if (frame.event === "question_asked") return s;
  if (s.rows.at(-1)?.role !== "assistant")
    s.rows.push({ id: `a-${id}`, role: "assistant", parts: [] });
  const index = s.rows.length - 1;
  const row = editRow(d, s.rows, index);
  const last = row.parts.length - 1;
  switch (frame.event) {
    case "reasoning_delta": {
      const part = row.parts[last];
      if (part?.type === "reasoning" && part.state === "streaming")
        editPart<typeof part>(d, row, last).text += frame.payload.delta;
      else
        row.parts.push({
          type: "reasoning",
          text: frame.payload.delta,
          state: "streaming",
        });
      break;
    }
    case "reasoning_completed":
      settle(d, s.rows, index);
      break;
    case "text_delta": {
      const part = row.parts[last];
      if (part?.type === "text")
        editPart<typeof part>(d, row, last).text += frame.payload.delta;
      else {
        settle(d, s.rows, index);
        row.parts.push({
          type: "text",
          text: frame.payload.delta,
          state: "streaming",
        });
      }
      break;
    }
    case "usage":
      show(d, row, "usage", { total_tokens: frame.payload.cumulative_tokens });
      break;
    case "context":
      if (frame.payload.context_limit)
        show(d, row, "context", {
          current_tokens: frame.payload.tokens_used,
          context_window: frame.payload.context_limit,
        });
      break;
    case "tool_execution_started":
    case "tool_execution_completed": {
      const p = frame.payload;
      settle(d, s.rows, index);
      const at = row.parts.findIndex(
        (x) => isTool(x) && x.toolCallId === p.tool_call_id,
      );
      let tool: AgentToolPart;
      if (at >= 0) tool = editPart<AgentToolPart>(d, row, at);
      else {
        tool = {
          type: "tool",
          toolCallId: p.tool_call_id,
          toolName: p.tool_name || "tool",
          state: "input-available",
        };
        row.parts.push(tool);
      }
      if (p.arguments) tool.input = toolInput(p.arguments);
      if (frame.event === "tool_execution_started") {
        const prior = metaOf(tool.output);
        tool.output = withMeta(undefined, runMeta(p, prior.chunks));
      }
      if (frame.event === "tool_execution_completed") finish(tool, p);
      break;
    }
    case "agent_spawned":
    case "agent_completed":
    case "agent_failed": {
      const p = frame.payload;
      const key = String(p.child_id);
      let card = editSubagent(d, s.rows, (data) => data.id === key);
      if (!card) {
        card = {
          type: "data",
          name: "subagent",
          id: key,
          data: {
            id: key,
            title: p.label || "Subagent",
            label: p.label,
            state: "running",
            messages: [],
          },
        };
        row.parts.push(card);
      }
      const data = card.data;
      data.task = p.prompt || data.task;
      data.callId = p.parent_call_id || p.tool_call_id || data.callId;
      data.state =
        frame.event === "agent_spawned"
          ? "running"
          : frame.event === "agent_completed"
            ? "completed"
            : "failed";
      if (!data.messages.length && p.output_text)
        data.messages = [
          {
            id: key,
            role: "assistant",
            parts: [{ type: "text", text: p.output_text }],
          },
        ];
      break;
    }
  }
  return s;
}

const parseInput = (raw: string): ToolArguments => {
  const value: unknown = JSON.parse(raw);
  return isRecord(value) ? value : {};
};
function settleQuestions(
  pending: State["pending"],
  toolCallId: string,
): State["pending"] {
  const open = Object.entries(pending).filter(
    ([, q]) => q.metadata?.tool_call_id !== toolCallId,
  );
  return open.length === Object.keys(pending).length
    ? pending
    : Object.fromEntries(open);
}

export function historical(data: SessionHistory): State {
  const s = initial(),
    tools = new Map<string, AgentToolPart>();
  for (const [index, m] of data.messages.entries()) {
    if (m.role === "system") continue;
    if (m.role === "tool") {
      const t = m.tool_call_id ? tools.get(m.tool_call_id) : undefined;
      if (t) {
        t.output = widgetOutput(t, m.content);
        t.state = "output-available";
      }
      continue;
    }
    const parts: AgentPart[] =
      typeof m.content === "string"
        ? [{ type: "text", text: m.content }]
        : normalizeAgentParts(
            (m.content || []).flatMap((part) =>
              typeof part.type === "string"
                ? [{ ...part, type: part.type }]
                : [],
            ),
          );
    const row: Row = { id: `h-${index}`, role: m.role, parts };
    for (const call of m.tool_calls || []) {
      const tool: AgentToolPart = {
        type: "tool",
        toolCallId: call.id,
        toolName: call.function.name,
        input: toolInput(parseInput(call.function.arguments)),
        state: "input-available",
      };
      row.parts.push(tool);
      tools.set(call.id, tool);
    }
    s.rows.push(row);
  }
  for (const [i, [event, payload]] of data.events.entries()) {
    if (event === "context" && !payload.parent_id) s.context = contextOf(payload);
    if (event === "usage" && !payload.parent_id) s.usage = usageOf(payload);
    if (event === "tool_execution_completed" && !payload.parent_id) {
      const tool = tools.get(String(payload.tool_call_id));
      if (tool) finish(tool, payload as ToolFacts);
    }
    if (
      event === "agent_spawned" ||
      event === "agent_completed" ||
      event === "agent_failed" ||
      event === "subagent_step"
    )
      Object.assign(
        s,
        reduce(s, { type: "event", event, payload } as EventFrame, -i - 1),
      );
  }
  const completed = new Set(data.events.filter(([event]) => event === "run_completed")
    .map(([, payload]) => payload.run_id).filter(Boolean));
  for (const [event, payload] of data.events) {
    if (event !== "run_summary" || payload.kind !== "turn_recap" ||
        typeof payload.summary !== "string" || !payload.summary.trim() ||
        !completed.has(payload.run_id) || !Number.isInteger(payload.message_index)) continue;
    const index = s.rows.findIndex((row) => row.id === `h-${payload.message_index}` && row.role === "assistant");
    if (index < 0) continue;
    s.rows = s.rows.filter((row) => !row.recap);
    const at = s.rows.findIndex((row) => row.id === `h-${payload.message_index}`);
    s.rows.splice(at + 1, 0, { id: `recap-history`, role: "assistant", parts: [], recap: {
      label: typeof payload.label === "string" && payload.label.trim() ? payload.label : "Turn recap",
      summary: payload.summary.trim(),
    } });
  }
  return s;
}

function widgetOutput(
  tool: AgentToolPart,
  value: unknown,
  hits?: SearchHit[] | null,
  startLine: number | null = null,
) {
  if (tool.toolName === "search" && hits)
    return { results: hits, total: hits.length };
  if (tool.toolName === "patch" && typeof value === "string")
    return { message: value };
  if (tool.toolName === "read_file" && typeof value === "string")
    return readFileOutput(value, startLine);
  if (tool.toolName === "ask_user" && typeof value === "string")
    return { answer: value };
  return value;
}
type ReadFileOutput = { content: string; startLine?: number };
function readFileOutput(text: string, startLine: number | null): ReadFileOutput {
  if (startLine === null) return { content: text };
  const lines = text.split("\n");
  const prefix = (index: number, width: number) =>
    `${String(startLine + index).padStart(width)}|`;
  const widest = Math.max(4, String(startLine + lines.length - 1).length);
  let width = Math.max(4, String(startLine).length);
  while (width <= widest && !lines[0].startsWith(prefix(0, width))) width += 1;
  if (width > widest) return { content: text };
  const code: string[] = [];
  for (const line of lines) {
    const own = prefix(code.length, width);
    if (!line.startsWith(own)) break;
    code.push(line.slice(own.length));
  }
  return { content: code.join("\n"), startLine };
}
function withMeta(value: unknown, meta: RunMeta) {
  const present = Object.values(meta).some((item) => item !== undefined);
  if (!present) return value;
  const base = isRecord(value)
    ? value
    : value === undefined
      ? {}
      : { output: value };
  return { ...base, ...meta };
}
