// @vitest-environment jsdom
import { afterEach, expect, it, vi } from "vitest";
import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
  act,
} from "@testing-library/react";
import { App } from "./main";
// The held session's event stream: named events, `id: <session>:<hold>:<n>`, open
// between runs, with each run's end as `done`.
let source: any;
class Stream {
  static CLOSED = 2;
  readyState = 1;
  url: string;
  onopen: any;
  onerror: any;
  listeners: Record<string, (message: any) => void> = {};
  constructor(url: string) {
    this.url = url;
    source = this;
    queueMicrotask(() => this.onopen?.());
  }
  addEventListener(name: string, listener: (message: any) => void) {
    this.listeners[name] = listener;
  }
  emit(ordinal: number, event_type: string, payload: object) {
    this.listeners[event_type]?.({
      lastEventId: `session-1:hold1:${ordinal}`,
      data: JSON.stringify({ event_type, payload }),
    });
  }
  close() {
    this.readyState = 2;
  }
}
const server = (calls: any[]) =>
  vi.fn(async (url, options) => {
    calls.push([url, options]);
    const path = String(url);
    const body =
      path === "/api/sessions" && options?.method === "POST"
        ? { session_id: "session-1", model: "local:test" }
        : path === "/api/sessions"
          ? []
          : path === "/api/models"
            ? { defaultProviderId: "", providers: [] }
            : path === "/api/runs"
              ? { run_id: "run-1", session_id: "session-1", status: "queued", events_url: "/api/runs/run-1/events" }
              : path.endsWith("/answer") || path.endsWith("/interrupt")
                ? null
                : { owned: true, messages: [], events: [], children: [], model: "", cursor: 0, hold: "hold1", running: "" };
    return {
      ok: true,
      status: body === null ? 204 : 200,
      json: async () => body,
    };
  });
// main.tsx applies SSE frames together on the next animation frame.
const paint = () =>
  act(
    () =>
      new Promise<void>((resolve) => requestAnimationFrame(() => resolve())),
  );
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  sessionStorage.clear();
});
it("opens the session returned by the agent after one fork click", async () => {
  sessionStorage.setItem("symphony-session", "source");
  const fetcher = vi.fn(async (url: string, options: RequestInit) => {
    const reply = (body: unknown) => ({ ok: true, json: async () => body });
    if (url === "/api/sessions")
      return reply([{ session_id: "source", first_message: "Original conversation" }]);
    if (url.endsWith("/fork")) {
      expect(JSON.parse(String(options.body))).toEqual({});
      return reply({ type: "event", event: "session_created", payload: { session_id: "forked" } });
    }
    if (url === "/api/models") return reply({ defaultProviderId: "", default: "", providers: [] });
    if (url === "/api/commands") return reply([]);
    return reply({ owned: false, model: "", events: [], children: [], messages: [
      { role: "user", content: url.endsWith("/forked") ? "Inherited prompt" : "Original prompt" },
    ] });
  });
  vi.stubGlobal("fetch", fetcher);
  render(<App />);
  fireEvent.click(await screen.findByRole("button", { name: "Fork session" }));
  await screen.findByText("Inherited prompt");
  expect(sessionStorage.getItem("symphony-session")).toBe("forked");
});

it("loads history, streams a run, renders SDK tool/approval/subagent widgets", async () => {
  vi.stubGlobal("EventSource", Stream);
  const calls: any[] = [];
  vi.stubGlobal("fetch", server(calls));
  render(<App />);
  // The SDK composer starts the session on the first prompt.
  const input = await screen.findByLabelText("Coding task");
  fireEvent.change(input, { target: { value: "Build a report" } });
  fireEvent.click(screen.getByRole("button", { name: "Send message" }));
  // The new session's event stream opens from the history's cursor.
  await waitFor(() =>
    expect(source?.url).toContain("/api/sessions/session-1/events?after=session-1:hold1:0&token="),
  );
  await waitFor(() => expect(screen.queryByText("reconnecting…")).toBeNull());
  const run = calls.find(([url]) => url === "/api/runs");
  expect(JSON.parse(run[1].body)).toEqual({ message: "Build a report", session_id: "session-1" });
  expect(calls.findIndex(([url]) => url === "/api/sessions")).toBeLessThan(
    calls.findIndex(([url]) => url === "/api/runs"),
  );
  const events: [string, object][] = [
    ["run_started", { prompt: "Build a report" }],
    ["text_delta", { delta: "Working on it" }],
    [
      "tool_execution_started",
      {
        tool_call_id: "p",
        tool_name: "patch",
        arguments: { path: "a.py", old_str: "old", new_str: "new" },
      },
    ],
    ["agent_spawned", { child_id: "c", label: "Research", prompt: "Inspect code" }],
    [
      "tool_execution_started",
      {
        tool_call_id: "w",
        tool_name: "write_file",
        arguments: { path: "report.md", content: "# Done" },
      },
    ],
    [
      "tool_execution_completed",
      { tool_call_id: "w", status: "success", result: "wrote report.md" },
    ],
    ["usage", { prompt_tokens: 1200, completion_tokens: 80, cumulative_tokens: 1280 }],
    ["plugin_event", { plugin: "build-verify", topic: "browser.assert_text",
      data: { action: "assert_text", status: "completed", diagnostics: 2 } }],
    ["plugin_event", { plugin: "build-verify", topic: "browser.screenshot",
      data: { action: "screenshot", status: "completed", jpeg: "YWJj", widget: { title: "Browser", message: "Captured", detail: "1 assertion passed · 2 diagnostics" } } }],
    ["context", { tokens_used: 92200, context_limit: 128000 }],
    [
      "question_asked",
      { request_id: "q", question: "Allow writing?", choices: ["Allow once", "Deny"] },
    ],
  ];
  await act(async () => {
    // Ordinals count events the page does not listen for, too.
    events.forEach(([name, payload], i) => source.emit(2 * i + 1, name, payload));
  });
  await paint();
  // The user turn comes from the protocol's run_started prompt.
  expect(screen.getAllByText("Build a report").length).toBeGreaterThan(0);
  expect(screen.getByText("1 assertion passed · 2 diagnostics")).toBeTruthy();
  expect(screen.getByAltText("Browser preview").getAttribute("src")).toBe("data:image/jpeg;base64,YWJj");
  expect(screen.getByText("Working on it")).toBeTruthy();
  expect(screen.getByText("Allow writing?")).toBeTruthy();
  expect(screen.getByText("Research")).toBeTruthy();
  // A written file renders as its own tool event, with no artifact card.
  expect(screen.getByText("write_file")).toBeTruthy();
  expect(
    screen.getByLabelText("Context and token usage").textContent,
  ).toContain("total 1,280");
  // The header gauge: context event totals, usage rows only for present fields.
  const meter = screen.getByLabelText(/^Context 72% full/);
  expect(meter.getAttribute("data-level")).toBe("warning");
  expect(meter.textContent).toContain("92.2k / 128k");
  expect(meter.textContent).toContain("Input1.2k");
  expect(meter.textContent).toContain("Output80");
  expect(meter.textContent).not.toContain("Reasoning");
  expect(meter.textContent).not.toContain("Cached");
  // While the run is live the SDK send button becomes the stop control,
  // and the header shows Stop run from the derived busy flag.
  expect(screen.getByRole("button", { name: "Stop response" })).toBeTruthy();
  expect(screen.getByRole("button", { name: "Stop run" })).toBeTruthy();
  fireEvent.click(screen.getByText("Allow once"));
  const confirm = screen.getByRole("button", {
    name: /confirm|submit|send answer/i,
  });
  fireEvent.click(confirm);
  await waitFor(() =>
    expect(
      calls.some(
        ([url, options]) =>
          url === "/api/runs/run-1/answer" && options.body.includes("Allow once"),
      ),
    ).toBe(true),
  );
  // The question closes locally; the protocol has no answered frame.
  await waitFor(() => expect(screen.queryByText("Allow writing?")).toBeNull());
  // A replayed event id (a reconnect) must not append duplicate text.
  await act(async () => source.emit(3, "text_delta", { delta: "Working on it" }));
  await paint();
  expect(screen.getAllByText("Working on it")).toHaveLength(1);
  // The run's end arrives as `done`; the stream stays open for what follows.
  await act(async () =>
    source.emit(30, "done", { run_id: "run-1", status: "completed", error: null }),
  );
  // The SDK settles the composer immediately; the session reducer applies the
  // same done frame on its next paint. Wait for both independently.
  await screen.findByRole("button", { name: "Send message" });
  await waitFor(() =>
    expect(screen.queryByRole("button", { name: "Stop run" })).toBeNull(),
  );
  expect(source.readyState).toBe(1);
  // A background subagent's output after the run still reaches the page.
  await act(async () =>
    source.emit(31, "agent_completed", { agent_id: "c", child_id: "c", label: "Research", result: "Found it" }),
  );
  await paint();
  expect(screen.getByText("Research")).toBeTruthy();
});

it("reopens the session when the server drops the stream for good", async () => {
  vi.stubGlobal("EventSource", Stream);
  const calls: any[] = [];
  vi.stubGlobal("fetch", server(calls));
  render(<App />);
  const input = await screen.findByLabelText("Coding task");
  fireEvent.change(input, { target: { value: "Build a report" } });
  fireEvent.click(screen.getByRole("button", { name: "Send message" }));
  await waitFor(() => expect(source?.url).toContain("/api/sessions/session-1/events"));
  const reads = () => calls.filter(([url]) => url === "/api/sessions/session-1").length;
  const before = reads();
  const dropped = source;
  await act(async () => {
    dropped.readyState = Stream.CLOSED;
    dropped.onerror();
  });
  await waitFor(() => expect(reads()).toBe(before + 1));
  await waitFor(() => expect(source).not.toBe(dropped));
});

it("answers an approval card with the chosen choice through the run's answer route", async () => {
  vi.stubGlobal("EventSource", Stream);
  const calls: any[] = [];
  vi.stubGlobal("fetch", server(calls));
  render(<App />);
  const input = await screen.findByLabelText("Coding task");
  fireEvent.change(input, { target: { value: "Fix health" } });
  fireEvent.click(screen.getByRole("button", { name: "Send message" }));
  await waitFor(() => expect(source?.listeners.question_asked).toBeTruthy());
  await waitFor(() => expect(screen.queryByText("reconnecting…")).toBeNull());
  await act(async () => {
    source.emit(1, "run_started", { prompt: "Fix health" });
    source.emit(4, "question_asked", {
      request_id: "q-7",
      question: "Overwrite existing file `app/api.py`?",
      choices: ["Allow once", "Always allow", "Deny"],
      default: "Allow once",
      kind: "approval",
      target: "app/api.py",
      detail: "Overwrite existing file `app/api.py`?",
      bytes: 29,
    });
  });
  await paint();
  const card = screen.getByRole("region", { name: "Approval required" });
  expect(card.textContent).toContain("app/api.py");
  expect(card.textContent).toContain("29 bytes");
  const posted = () => calls.filter(([url]) => String(url) === "/api/runs").length;
  const before = posted();
  fireEvent.click(screen.getByRole("button", { name: "Always allow" }));
  await waitFor(() =>
    expect(calls.some(([url]) => String(url) === "/api/runs/run-1/answer")).toBe(true),
  );
  const [, options] = calls.find(([url]) => String(url) === "/api/runs/run-1/answer");
  expect(JSON.parse(options.body)).toEqual({ request_id: "q-7", value: "Always allow" });
  // An approval is never sent as a chat message.
  expect(posted()).toBe(before);
  await waitFor(() =>
    expect(screen.queryByRole("region", { name: "Approval required" })).toBeNull(),
  );
});

it("stops the run through its interrupt route and shows a failed run's error", async () => {
  vi.stubGlobal("EventSource", Stream);
  const calls: any[] = [];
  vi.stubGlobal("fetch", server(calls));
  render(<App />);
  const input = await screen.findByLabelText("Coding task");
  fireEvent.change(input, { target: { value: "Long task" } });
  fireEvent.click(screen.getByRole("button", { name: "Send message" }));
  await waitFor(() => expect(source?.listeners.run_started).toBeTruthy());
  await act(async () => source.emit(1, "run_started", { prompt: "Long task" }));
  await paint();
  fireEvent.click(await screen.findByRole("button", { name: "Stop response" }));
  await waitFor(() =>
    expect(calls.some(([url]) => url === "/api/runs/run-1/interrupt")).toBe(true),
  );
  await act(async () =>
    source.emit(2, "done", { run_id: "run-1", status: "failed", error: null }),
  );
  await paint();
  expect(await screen.findByText("Run failed")).toBeTruthy();
});

it("follows the OS theme on the chat root and names no outside brand", async () => {
  vi.stubGlobal("fetch", server([]));
  const listeners = new Set<() => void>();
  let dark = true;
  vi.stubGlobal("matchMedia", (query: string) => ({
    get matches() {
      return query.includes("dark") && dark;
    },
    media: query,
    addEventListener: (_: string, listener: () => void) => listeners.add(listener),
    removeEventListener: (_: string, listener: () => void) => listeners.delete(listener),
  }));
  const { container } = render(<App />);
  await screen.findByLabelText("Coding task");
  const root = container.querySelector(".chat-root");
  await waitFor(() => expect(root?.getAttribute("data-theme")).toBe("dark"));
  dark = false;
  act(() => listeners.forEach((listener) => listener()));
  await waitFor(() => expect(root?.getAttribute("data-theme")).toBe("light"));
  expect(document.body.textContent).not.toMatch(/vercel|geist/i);
  expect(screen.getByRole("img", { name: "Symphony" }).getAttribute("src")).toBe(
    "/symphony-logo.svg",
  );
});
