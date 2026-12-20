// Dev-only API mock for reviewing the UI (`npx vite` then open /demo/).
// Not part of the production bundle: vite builds only ../index.html.
const now = Date.now();
const iso = (hoursAgo: number) => new Date(now - hoursAgo * 3600e3).toISOString();
type Session = {
  session_id: string;
  handle: string;
  first_message: string;
  updated_at: string;
  message_count: number;
  active: boolean;
  owned: boolean;
};
const handleOf = (id: string, title: string) =>
  `${title.toLowerCase().replace(/[^a-z0-9]+/g, "-").slice(0, 32).replace(/-$/, "") || "thread"}-${id.slice(0, 8)}`;
const rows: [string, string, number, number, boolean][] = [
  ["hist", "Improve session recovery after a disconnect", 1, 14, false],
  ["tui", "Review the tool approval policy", 0.2, 22, true],
  ["s3", "Add retry handling to the API client", 5, 9, false],
  ["s4", "Explore the persistence architecture", 30, 31, false],
  ["s5", "Fix flaky checkpoint test on Windows", 70, 6, false],
  ["s6", "Document the stdio protocol v2 frames", 400, 18, false],
];
const sessions: Session[] = rows.map(([session_id, first_message, hours, message_count, active]) => ({
  session_id,
  handle: handleOf(session_id, first_message),
  first_message,
  updated_at: iso(hours),
  message_count,
  active,
  owned: false,
}));

const call = (id: string, name: string, args: object) => ({
  id,
  type: "function",
  function: { name, arguments: JSON.stringify(args) },
});
const history = {
  messages: [
    { role: "system", content: "…" },
    { role: "user", content: "Improve session recovery after a disconnect" },
    {
      role: "assistant",
      content: "I'll trace how the client resumes its event stream first.",
      tool_calls: [
        call("r1", "read_file", { path: "src/session.ts" }),
        call("g1", "search", { query: "lastEventId" }),
      ],
    },
    {
      role: "tool",
      tool_call_id: "r1",
      content:
        "   1|export function connect(id: string) {\n   2|  const cursor = 0;\n   3|  return new EventSource(`/events/${id}?after=${cursor}`);\n   4|}\n",
    },
    {
      role: "tool",
      tool_call_id: "g1",
      content:
        "2 content matches\nsrc/server.py:88:        cursor = int(self.headers.get(\"Last-Event-ID\") or 0)\nsrc/session.ts:3:  return new EventSource(`/events/${id}?after=${cursor}`);",
    },
    {
      role: "assistant",
      content: "",
      tool_calls: [
        call("p1", "patch", {
          path: "src/session.ts",
          old_str: "  const cursor = 0;\n",
          new_str: "  const cursor = lastEventId(id);\n",
        }),
        call("b1", "bash", { command: "npm test -- session" }),
      ],
    },
    { role: "tool", tool_call_id: "p1", content: "Patched src/session.ts" },
    {
      role: "tool",
      tool_call_id: "b1",
      content: "PASS  src/session.test.ts (4 tests)\nTests: 4 passed, 4 total",
    },
    {
      role: "assistant",
      content:
        "The client now resumes from its **last event id**, so a refresh keeps the conversation in order.\n\n- `connect()` reads the stored cursor\n- the server replays everything after it\n- duplicate ids are ignored\n\n```ts\nconst cursor = lastEventId(id);\n```\n\nThe session tests pass.",
    },
  ],
  events: [
    [
      "tool_execution_completed",
      {
        tool_call_id: "r1",
        tool_name: "read_file",
        status: "success",
        result:
          "   1|export function connect(id: string) {\n   2|  const cursor = 0;\n   3|  return new EventSource(`/events/${id}?after=${cursor}`);\n   4|}\n",
        duration_ms: 18,
        summary: { lines: 4, matches: null, added: null, removed: null, start_line: 1 },
      },
    ],
    [
      "tool_execution_completed",
      {
        tool_call_id: "g1",
        tool_name: "search",
        status: "success",
        duration_ms: 40,
        summary: { lines: null, matches: 2, added: null, removed: null, start_line: null },
        search_results: [
          { path: "src/server.py", line: 88, text: '        cursor = int(self.headers.get("Last-Event-ID") or 0)' },
          { path: "src/session.ts", line: 3, text: "  return new EventSource(`/events/${id}?after=${cursor}`);" },
        ],
      },
    ],
    [
      "tool_execution_completed",
      {
        tool_call_id: "p1",
        tool_name: "patch",
        status: "success",
        result: "Patched src/session.ts",
        duration_ms: 26,
        summary: { lines: null, matches: null, added: 1, removed: 1, start_line: 2 },
      },
    ],
    [
      "tool_execution_completed",
      {
        tool_call_id: "b1",
        tool_name: "bash",
        status: "success",
        result: "PASS  src/session.test.ts (4 tests)\nTests: 4 passed, 4 total",
        duration_ms: 1400,
        exit_code: 0,
        summary: { lines: 2, matches: null, added: null, removed: null, start_line: null },
      },
    ],
  ],
  children: [],
};

const info = { path: "/Users/you/code/symphony", display: "~/code/symphony", name: "symphony", branch: "feat/symphony-web" };
const models = {
  defaultProviderId: "openai",
  providers: [
    { id: "openai", label: "openai", defaultModel: "openai:gpt-6.1", models: [
      { id: "openai:gpt-6.1", label: "gpt-6.1", thinkingLevels: ["low", "medium", "high", "xhigh"] },
      { id: "openai:gpt-6.1-mini", label: "gpt-6.1-mini", thinkingLevels: ["low", "medium", "high"] },
    ] },
    { id: "anthropic", label: "anthropic", defaultModel: "anthropic:claude-opus-5-5", models: [
      { id: "anthropic:claude-opus-5-5", label: "claude-opus-5-5", thinkingLevels: ["low", "medium", "high", "max"] },
      { id: "anthropic:claude-sonnet-5-5", label: "claude-sonnet-5-5" },
    ] },
  ],
};
const sessionModels: Record<string, string> = {};
// core_server runs, and each held session's stream: every event of its runs
// in order, and each run's end as `done`; it stays open between runs.
type Listener = (event: string, payload: object, ordinal: number) => void;
type Run = {
  session: string;
  status: "queued" | "running" | "completed" | "failed" | "cancelled";
};
type Stream = { events: [string, object][]; listeners: Set<Listener> };
const runs: Record<string, Run> = {};
const streams: Record<string, Stream> = {};
const streamOf = (session: string) => (streams[session] ??= { events: [], listeners: new Set() });
const publish = (session: string, event: string, payload: object) => {
  const s = streamOf(session);
  s.events.push([event, payload]);
  s.listeners.forEach((l) => l(event, payload, s.events.length));
};
const emit = (run: string, event: string, payload: object) => {
  if (runs[run].status === "running") publish(runs[run].session, event, payload);
};
const end = (run: string, status: Run["status"]) => {
  if (runs[run].status !== "running" && runs[run].status !== "queued") return;
  runs[run].status = status;
  publish(runs[run].session, "done", { run_id: run, status, error: null });
};
// started_at is epoch seconds, as the harness sends it.
const startedAt = () => Date.now() / 1000;
let waiting: (() => void) | null = null;
async function play(id: string, prompt: string) {
  const step = (ms: number) => new Promise((r) => setTimeout(r, ms));
  runs[id].status = "running";
  emit(id, "run_started", { prompt });
  for (const delta of ["Looking at how ", "the retry policy is wired ", "before changing it."]) {
    await step(250);
    emit(id, "reasoning_delta", { delta });
  }
  await step(300);
  emit(id, "tool_execution_started", { tool_call_id: "t1", tool_name: "read_file", arguments: { path: "src/client.ts" }, started_at: startedAt() });
  await step(500);
  emit(id, "tool_execution_completed", { tool_call_id: "t1", tool_name: "read_file", status: "success", result: "   1|export async function request(url: string) {\n   2|  return fetch(url);\n   3|}\n", duration_ms: 22, summary: { lines: 3, matches: null, added: null, removed: null, start_line: 1 } });
  emit(id, "tool_execution_started", { tool_call_id: "sh", tool_name: "bash", arguments: { command: "npm test -- client" }, started_at: startedAt() });
  await step(200);
  emit(id, "tool_execution_output", { tool_call_id: "sh", delta: "FAIL src/client.test.ts\n", stream: "stdout" });
  emit(id, "tool_execution_output", { tool_call_id: "sh", delta: "Error: fetch is not defined\n", stream: "stderr" });
  await step(300);
  emit(id, "tool_execution_completed", { tool_call_id: "sh", tool_name: "bash", status: "error", result: "exit=1\nError: fetch is not defined", duration_ms: 860, exit_code: 1, summary: { lines: 2, matches: null, added: null, removed: null, start_line: null } });
  emit(id, "tool_execution_started", { tool_call_id: "t2", tool_name: "patch", arguments: { path: "src/client.ts", old_str: "  return fetch(url);\n", new_str: "  return withRetry(() => fetch(url), { attempts: 3 });\n" }, started_at: startedAt() });
  await step(400);
  emit(id, "tool_execution_completed", { tool_call_id: "t2", tool_name: "patch", status: "success", result: "Patched src/client.ts at line 2 (1 replacement)", duration_ms: 14, summary: { lines: null, matches: null, added: 1, removed: 1, start_line: 2 } });
  emit(id, "usage", { prompt_tokens: 4200, completion_tokens: 310, cumulative_tokens: 4510 });
  emit(id, "context", { tokens_used: 4200, context_limit: 200000 });
  emit(id, "question_asked", { request_id: "q1", kind: "approval", question: "Overwrite src/retry.ts? It already exists.", detail: "It already exists and will be overwritten.", target: "src/retry.ts", bytes: 248, choices: ["Deny", "Always allow", "Allow once"], default: "Allow once" });
  await new Promise<void>((resolve) => (waiting = resolve));
  emit(id, "tool_execution_started", { tool_call_id: "w1", tool_name: "write_file", arguments: { path: "src/retry.ts", content: "export async function withRetry<T>(fn: () => Promise<T>, { attempts = 3 } = {}) {\n  for (let i = 1; ; i++) {\n    try { return await fn(); } catch (e) { if (i >= attempts) throw e; }\n  }\n}\n" }, started_at: startedAt() });
  await step(300);
  emit(id, "tool_execution_completed", { tool_call_id: "w1", tool_name: "write_file", status: "success", result: "Wrote src/retry.ts" });
  emit(id, "agent_spawned", { child_id: "c1", label: "Test writer", prompt: "Cover withRetry with unit tests" });
  await step(900);
  emit(id, "agent_completed", { child_id: "c1", label: "Test writer", output_text: "Added 3 tests for withRetry; all pass." });
  for (const delta of ["Requests now retry up to **three times** ", "through `withRetry`, and a subagent added tests for it."]) {
    await step(200);
    emit(id, "text_delta", { delta });
  }
  emit(id, "usage", { prompt_tokens: 6100, completion_tokens: 420, cumulative_tokens: 11030 });
  emit(id, "run_completed", { duration_ms: 18400 });
  end(id, "completed");
}
const start = (session: string, prompt: string) => {
  const id = `run-${Date.now()}`;
  runs[id] = { session, status: "queued" };
  const s = sessions.find((x) => x.session_id === session);
  if (s && !s.first_message) s.first_message = prompt;
  void play(id, prompt);
  return { run_id: id, session_id: session, status: "queued", events_url: `/api/runs/${id}/events` };
};

const json = (data: unknown, status = 200) =>
  new Response(JSON.stringify(data), { status, headers: { "Content-Type": "application/json" } });
const owned = new Set<string>();
const realFetch = window.fetch.bind(window);
window.fetch = async (input: RequestInfo | URL, init?: RequestInit) => {
  const url = new URL(String(input), location.href);
  if (!url.pathname.startsWith("/api/")) return realFetch(input, init);
  const parts = url.pathname.split("/").filter(Boolean);
  const body = init?.body ? JSON.parse(String(init.body)) : {};
  if (url.pathname === "/api/info") return json(info);
  if (url.pathname === "/api/models") return json(models);
  if (url.pathname === "/api/sessions" && init?.method === "POST") {
    const id = `live-${Date.now()}`;
    if (body.model) sessionModels[id] = body.model;
    owned.add(id);
    sessions.unshift({ session_id: id, handle: handleOf(id, ""), first_message: "", updated_at: new Date().toISOString(), message_count: 0, active: true, owned: true });
    return json({ session_id: id });
  }
  if (url.pathname === "/api/sessions")
    return json(sessions.map((s) => ({ ...s, owned: owned.has(s.session_id), active: s.active || owned.has(s.session_id) })));
  const [, kind, id, action] = parts;
  if (kind === "runs") {
    if (!id && init?.method === "POST") return json(start(body.session_id, body.message), 202);
    const run = runs[id];
    if (!run) return json({ detail: "Run not found" }, 404);
    if (action === "answer") {
      waiting?.();
      return new Response(null, { status: 204 });
    }
    if (action === "interrupt") {
      if (run.status !== "running" && run.status !== "queued") return json({ interrupted: false });
      end(id, "cancelled");
      return json({ interrupted: true });
    }
    return json({ run_id: id, session_id: run.session, status: run.status });
  }
  if (action === "resume") {
    if (body.model) sessionModels[id] = body.model;
    owned.add(id);
    return json({ session_id: id });
  }
  if (action === "runs") return json(start(id, body.message), 202);
  if (!action)
    return json({
      ...(id === "hist" ? history : { messages: [], events: [], children: [] }),
      owned: owned.has(id),
      model: owned.has(id) ? sessionModels[id] || models.providers[0].defaultModel : "",
      // The mock keeps no transcript: its stream replays from the start.
      cursor: 0,
      hold: "demo",
      running: Object.keys(runs).find((run) => runs[run].session === id && runs[run].status === "running") ?? "",
    });
  return json({ detail: "Not found" }, 404);
};

// The session stream: named events with `id: <session>:<hold>:<n>`, from `after`.
class MockEventSource {
  static CLOSED = 2;
  readyState = 1;
  onopen: (() => void) | null = null;
  onerror: (() => void) | null = null;
  private handlers: Record<string, (e: { lastEventId: string; data: string }) => void> = {};
  private listener: Listener;
  private stream: Stream;
  constructor(url: string) {
    const at = new URL(url, location.href);
    const session = at.pathname.split("/")[3];
    const raw = at.searchParams.get("after") ?? "0";
    const after = raw.includes(":") ? Number(raw.slice(raw.lastIndexOf(":") + 1)) : Number(raw);
    this.stream = streamOf(session);
    this.listener = (event, payload, n) =>
      this.handlers[event]?.({ lastEventId: `${session}:demo:${n}`, data: JSON.stringify({ event_type: event, payload }) });
    setTimeout(() => {
      this.onopen?.();
      this.stream.events.slice(after).forEach(([event, payload], i) => this.listener(event, payload, after + i + 1));
      this.stream.listeners.add(this.listener);
    });
  }
  addEventListener(event: string, handler: (e: { lastEventId: string; data: string }) => void) {
    this.handlers[event] = handler;
  }
  close() {
    this.stream.listeners.delete(this.listener);
  }
}
Object.defineProperty(window, "EventSource", { configurable: true, value: MockEventSource });
