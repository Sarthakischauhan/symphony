// @vitest-environment jsdom
import { afterEach, expect, it, vi } from "vitest";
import {
  finished,
  followSession,
  fromControlPlane,
  ordinal,
  RENDERED_EVENTS,
} from "./controlPlane";

it("maps a control-plane event to the frame the reducer renders", () => {
  expect(
    fromControlPlane({ event_type: "text_delta", payload: { delta: "hi" } }),
  ).toEqual([{ type: "event", event: "text_delta", payload: { delta: "hi" } }]);
  expect(RENDERED_EVENTS).not.toContain("run_completed");
});

it("raises a question as input_requested with its approval fields and metadata", () => {
  const payload = {
    request_id: "q-1",
    question: "Overwrite a.py?",
    choices: ["Allow once", "Deny"],
    default: "Allow once",
    kind: "approval",
    target: "a.py",
    detail: "Overwrite a.py?",
    bytes: 4,
    tool_call_id: "t-1",
  };
  const [event, input] = fromControlPlane({
    event_type: "question_asked",
    payload,
  });
  expect(event).toMatchObject({ type: "event", event: "question_asked" });
  expect(input).toMatchObject({
    type: "input_requested",
    request_id: "q-1",
    question: "Overwrite a.py?",
    choices: ["Allow once", "Deny"],
    kind: "approval",
    target: "a.py",
    bytes: 4,
  });
  expect(input).toHaveProperty("metadata.tool_call_id", "t-1");
});

it("ends a run from its status", () => {
  expect(finished({ run_id: "r", status: "completed" })).toEqual([
    { type: "done", status: "completed" },
  ]);
  expect(finished({ run_id: "r", status: "cancelled" })).toEqual([
    { type: "done", status: "interrupted" },
  ]);
  expect(finished({ run_id: "r", status: "failed", error: "boom" })).toEqual([
    { type: "error", message: "boom" },
    { type: "done", status: "errored" },
  ]);
});

it("reads the ordinal only from the stream's own event ids", () => {
  expect(ordinal("run-1:7", "run-1")).toBe(7);
  expect(ordinal("s:hold1:7", "s")).toBe(7);
  expect(ordinal("run-2:7", "run-1")).toBe(0);
  expect(ordinal("s:hold1:7", "other")).toBe(0);
  expect(ordinal("run-1:x", "run-1")).toBe(0);
  expect(ordinal("", "run-1")).toBe(0);
});

class Source {
  static CLOSED = 2;
  static last: Source;
  readyState = 1;
  onopen: (() => void) | null = null;
  onerror: (() => void) | null = null;
  listeners: Record<string, (message: { lastEventId: string; data: string }) => void> = {};
  closed = false;
  constructor(public url: string) {
    Source.last = this;
  }
  addEventListener(name: string, listener: (message: { lastEventId: string; data: string }) => void) {
    this.listeners[name] = listener;
  }
  emit(n: number, event_type: string, payload: object) {
    this.listeners[event_type]?.({ lastEventId: `s:h1:${n}`, data: JSON.stringify({ event_type, payload }) });
  }
  close() {
    this.closed = true;
  }
}
afterEach(() => vi.unstubAllGlobals());

it("follows a session's stream past its cursor, with each run's end and late events", () => {
  vi.stubGlobal("EventSource", Source);
  const frames: unknown[] = [];
  const ends: [string, unknown][] = [];
  let lost = 0;
  const close = followSession("s", 2, "/api/sessions/s/events?after=s:h1:2", {
    live: () => true,
    frame: (frame) => frames.push(frame),
    ended: (run, end) => ends.push([run, end]),
    connected: () => {},
    lost: () => lost++,
  });
  const source = Source.last;
  source.emit(2, "text_delta", { delta: "old" });
  source.emit(3, "text_delta", { delta: "new" });
  source.emit(4, "done", { run_id: "r", status: "failed", error: "ValueError: boom" });
  source.emit(5, "agent_completed", { agent_id: "c", child_id: "c" });
  expect(frames).toEqual([
    { type: "event", event: "text_delta", payload: { delta: "new" } },
    { type: "event", event: "agent_completed", payload: { agent_id: "c", child_id: "c" } },
  ]);
  expect(ends).toEqual([
    ["r", [{ type: "error", message: "ValueError: boom" }, { type: "done", status: "errored" }]],
  ]);
  // A dropped connection is retried by EventSource; a refused one is lost.
  source.onerror?.();
  expect(lost).toBe(0);
  source.readyState = Source.CLOSED;
  source.onerror?.();
  expect(lost).toBe(1);
  close();
  expect(source.closed).toBe(true);
});
