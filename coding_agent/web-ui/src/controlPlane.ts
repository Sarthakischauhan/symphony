// core_server run events as the stdio frames the reducer renders.
//
// Symphony Web streams each run from core_server's
// `GET /api/runs/{id}/events`: named SSE events with `id: <run>:<ordinal>` and
// `data: {event_type, payload}`. The stream ends when the run does, so its
// end state comes from `GET /api/runs/{id}` as a `done` frame.
import { parseFrame, type DoneFrame, type Frame } from "./frames";

export type ControlPlaneEvent = {
  event_type: string;
  payload: Record<string, unknown>;
};
export type RunStatus =
  "queued" | "running" | "completed" | "failed" | "cancelled";
// GET /api/runs/{id}
export type RunState = {
  run_id: string;
  status: RunStatus;
  error?: string | null;
};
// 202 from POST /api/runs and POST /api/sessions/{id}/runs
export type RunAccepted = {
  run_id: string;
  session_id: string;
  status: RunStatus;
  events_url: string;
};

// The control-plane events the reducer renders; everything else is dropped.
export const RENDERED_EVENTS = [
  "run_started",
  "text_delta",
  "reasoning_delta",
  "reasoning_completed",
  "usage",
  "context",
  "tool_execution_started",
  "tool_execution_completed",
  "tool_execution_output",
  "subagent_step",
  "agent_spawned",
  "agent_completed",
  "agent_failed",
  "question_asked",
  "artifact_created",
  "artifact_updated",
] as const;

// Approval fields lifted from the question onto input_requested, as stdio does.
const APPROVAL_FIELDS = ["target", "detail", "bytes"];
const QUESTION_FIELDS = [
  "request_id",
  "question",
  "choices",
  "default",
  "kind",
];

/** The frames one control-plane event becomes: the event, and for a question its input_requested. */
export function fromControlPlane(event: ControlPlaneEvent): Frame[] {
  const frame = parseFrame({
    type: "event",
    event: event.event_type,
    payload: event.payload,
  });
  if (!frame) return [];
  if (event.event_type !== "question_asked") return [frame];
  const body = event.payload;
  const metadata = Object.fromEntries(
    Object.entries(body).filter(([key]) => !QUESTION_FIELDS.includes(key)),
  );
  const requested = {
    type: "input_requested",
    ...Object.fromEntries(
      QUESTION_FIELDS.map((key) => [key, body[key] ?? null]),
    ),
    metadata,
    ...(body.kind === "approval"
      ? Object.fromEntries(
          APPROVAL_FIELDS.map((key) => [key, body[key] ?? null]),
        )
      : {}),
  };
  const input = parseFrame(requested);
  return input ? [frame, input] : [frame];
}

export const isFinished = (status: RunStatus) =>
  status === "completed" || status === "failed" || status === "cancelled";

/** A finished run's end: an error for a failure, then `done`. */
export function finished(run: RunState): Frame[] {
  const status: DoneFrame["status"] =
    run.status === "completed"
      ? "completed"
      : run.status === "cancelled"
        ? "interrupted"
        : "errored";
  const done: Frame = { type: "done", status };
  return run.status === "failed"
    ? [{ type: "error", message: run.error || "Run failed" }, done]
    : [done];
}

/** The transport ordinal of an event id `<run_id>:<ordinal>`; 0 when it is not for `runId`. */
export function ordinal(eventId: string, runId: string): number {
  const at = eventId.lastIndexOf(":");
  if (at < 0 || eventId.slice(0, at) !== runId) return 0;
  const value = Number(eventId.slice(at + 1));
  return Number.isInteger(value) && value > 0 ? value : 0;
}
