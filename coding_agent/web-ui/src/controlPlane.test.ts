import { expect, it } from "vitest";
import {
  finished,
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

it("reads the ordinal only from the run's own event ids", () => {
  expect(ordinal("run-1:7", "run-1")).toBe(7);
  expect(ordinal("run-2:7", "run-1")).toBe(0);
  expect(ordinal("run-1:x", "run-1")).toBe(0);
  expect(ordinal("", "run-1")).toBe(0);
});
