// @vitest-environment jsdom
import { describe, expect, it } from "vitest";
import { render, screen } from "@testing-library/react";
import { initial, reduce, historical } from "./events";
import { parseFrame } from "./frames";
import { MessageList } from "./MessageList";

describe("turn recaps", () => {
  it("renders only the latest recap, with separate heading and body", () => {
    const frame = (summary: string) => parseFrame({ type: "event", event: "run_summary", payload: { kind: "turn_recap", summary } })!;
    let state = reduce(initial(), frame("First"), 1);
    state = reduce(state, frame("Second"), 2);
    const { container } = render(<MessageList rows={state.rows} showUsage={false} />);
    expect(screen.queryByText("First")).toBeNull();
    expect(screen.getByText("Second")).toBeTruthy();
    expect(container.querySelector(".turn-recap-heading")?.textContent).toBe("Turn recap");
    expect(container.querySelector(".turn-recap-content")?.textContent).toBe("Second");
  });

  it("ignores stale recaps while busy and restores only the latest anchored recap", () => {
    let state = reduce(initial(), { type: "event", event: "run_started", payload: { prompt: "go" } }, 1);
    state = reduce(state, { type: "event", event: "run_summary", payload: { kind: "turn_recap", summary: "stale" } }, 2);
    expect(state.rows.some((row) => row.recap)).toBe(false);
    const restored = historical({ messages: [{ role: "assistant", content: "one" }, { role: "assistant", content: "two" }], children: [], events: [
      ["run_completed", { run_id: "a" }], ["run_summary", { run_id: "a", kind: "turn_recap", message_index: 0, summary: "old" }],
      ["run_completed", { run_id: "b" }], ["run_summary", { run_id: "b", kind: "turn_recap", message_index: 1, summary: "new" }],
    ] });
    expect(restored.rows.filter((row) => row.recap).map((row) => row.recap?.summary)).toEqual(["new"]);
    expect(restored.rows.at(-1)?.recap?.summary).toBe("new");
  });
});
