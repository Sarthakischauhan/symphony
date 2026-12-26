// core_server run events as the protocol frames the reducer renders.
//
// Symphony Web follows each held session's `GET /api/sessions/{id}/events`:
// named SSE events with `id: <session>:<hold>:<n>` and `data: {event_type, payload}`,
// the same events core_server's run streams carry. It stays open between runs,
// so a background subagent's late output still arrives, and each run's end
// comes as a `done` event with the run's status.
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

const FINISHED: RunStatus[] = ["completed", "failed", "cancelled"];
const isFinished = (status: unknown): status is RunStatus =>
  FINISHED.some((item) => item === status);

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

/** The ordinal of an event id `<session>:<hold>:<n>`; 0 when it is not for `streamId`. */
export function ordinal(eventId: string, streamId: string): number {
  if (!eventId.startsWith(`${streamId}:`)) return 0;
  const value = Number(eventId.slice(eventId.lastIndexOf(":") + 1));
  return Number.isInteger(value) && value > 0 ? value : 0;
}

export type SessionStreamHandlers = {
  // False once the page has moved to another session.
  live: () => boolean;
  frame: (frame: Frame) => void;
  // A run's end, as the frames to apply.
  ended: (run: string, frames: Frame[]) => void;
  connected: (on: boolean) => void;
  // The server ended the stream for good (it no longer holds the cursor or
  // the session): read the session afresh.
  lost: () => void;
};

/** Follow a held session's event stream at `url` from event `cursor`; returns its close. */
export function followSession(
  sessionId: string,
  cursor: number,
  url: string,
  on: SessionStreamHandlers,
): () => void {
  const source = new EventSource(url);
  let seen = cursor;
  source.onopen = () => on.connected(true);
  // EventSource reconnects a dropped stream with Last-Event-ID by itself; it
  // closes for good only when the server refuses it.
  source.onerror = () => {
    if (!on.live()) return source.close();
    on.connected(false);
    if (source.readyState === EventSource.CLOSED) on.lost();
  };
  const read = (message: MessageEvent<string>) => {
    if (!on.live()) return;
    const seq = ordinal(message.lastEventId, sessionId);
    if (seq <= seen) return;
    seen = seq;
    const event: ControlPlaneEvent = JSON.parse(message.data);
    if (event.event_type !== "done")
      return fromControlPlane(event).forEach(on.frame);
    const { run_id, status, error } = event.payload;
    if (typeof run_id === "string" && isFinished(status))
      on.ended(
        run_id,
        finished({
          run_id,
          status,
          error: typeof error === "string" ? error : null,
        }),
      );
  };
  for (const name of [...RENDERED_EVENTS, "done"])
    source.addEventListener(name, read);
  return () => source.close();
}
