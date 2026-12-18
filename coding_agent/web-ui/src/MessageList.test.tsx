// @vitest-environment jsdom
import { describe, expect, it } from "vitest";
import { fireEvent, render, screen } from "@testing-library/react";
import { MessageList } from "./MessageList";
import type { Row } from "./events";

function sampleRows(): Row[] {
  return [
    {
      id: "assistant-1",
      role: "assistant",
      parts: [
        { type: "reasoning", text: "Checking the codebase first." },
        {
          type: "tool",
          toolCallId: "t1",
          toolName: "bash",
          state: "output-available",
          input: { command: "pytest -q" },
          output: { stdout: "10 passed", exit_code: 0 },
        },
        {
          type: "tool",
          toolCallId: "t2",
          toolName: "edit_file",
          state: "output-available",
          input: { path: "app.py", old_string: "a", new_string: "b" },
          output: { diff: "--- a/app.py\n+++ b/app.py\n@@ -1 +1 @@\n-a\n+b" },
        },
        {
          type: "tool",
          toolCallId: "t3",
          toolName: "bash",
          state: "output-error",
          input: { command: "false" },
          errorText: "exit 1",
        },
        { type: "text", text: "Done." },
      ],
    },
  ];
}

describe("MessageList widget disclosure", () => {
  it("closes all widgets on initial idle render (after refresh)", () => {
    const { container } = render(
      <div className="chat-messages-inner">
        <MessageList rows={sampleRows()} showUsage={false} busy={false} />
      </div>,
    );

    const details = Array.from(container.querySelectorAll("details"));
    expect(details.length).toBeGreaterThanOrEqual(3);
    for (const el of details) {
      expect(el.open).toBe(false);
    }
  });

  it("closes all widgets when a run finishes and preserves manual opens", () => {
    const rows = sampleRows();
    const { container, rerender } = render(
      <div className="chat-messages-inner">
        <MessageList rows={rows} showUsage={false} busy={true} />
      </div>,
    );

    const detailsWhileBusy = Array.from(container.querySelectorAll("details"));
    expect(detailsWhileBusy.some((el) => el.open)).toBe(true);

    rerender(
      <div className="chat-messages-inner">
        <MessageList rows={rows} showUsage={false} busy={false} />
      </div>,
    );

    const detailsAfterRun = Array.from(container.querySelectorAll("details"));
    for (const el of detailsAfterRun) {
      expect(el.open).toBe(false);
    }

    detailsAfterRun[0].open = true;

    rerender(
      <div className="chat-messages-inner">
        <MessageList rows={[...rows]} showUsage={false} busy={false} />
      </div>,
    );

    expect(detailsAfterRun[0].open).toBe(true);
  });

  it("marks single-line user bubbles as pill and multi-line user bubbles as stretched", () => {
    const userRows: Row[] = [
      {
        id: "u1",
        role: "user",
        parts: [{ type: "text", text: "One line prompt" }],
      },
      {
        id: "u2",
        role: "user",
        parts: [{ type: "text", text: "First line\nSecond line" }],
      },
    ];
    const { container } = render(
      <div className="chat-messages-inner">
        <MessageList rows={userRows} showUsage={false} busy={false} />
      </div>,
    );
    const bubbles = Array.from(
      container.querySelectorAll<HTMLElement>(".chat-message-bubble"),
    );
    expect(bubbles).toHaveLength(2);
    expect(bubbles[0].getAttribute("data-multiline")).toBe("false");
    expect(bubbles[1].getAttribute("data-multiline")).toBe("true");
  });

  it("folds consecutive tool-only rows into a quiet WorkGroup summary when idle", () => {
    const toolRows: Row[] = [
      {
        id: "t-1",
        role: "assistant",
        parts: [
          {
            type: "tool",
            toolCallId: "c1",
            toolName: "read_file",
            state: "output-available",
            input: { path: "a.py" },
            output: "ok",
          },
        ],
      },
      {
        id: "t-2",
        role: "assistant",
        parts: [
          {
            type: "tool",
            toolCallId: "c2",
            toolName: "grep_search",
            state: "output-available",
            input: { query: "foo" },
            output: "1 match",
          },
        ],
      },
      {
        id: "a-final",
        role: "assistant",
        parts: [{ type: "text", text: "All done." }],
      },
    ];

    render(
      <div className="chat-messages-inner">
        <MessageList rows={toolRows} showUsage={false} busy={false} />
      </div>,
    );

    const toggle = screen.getByRole("button", { name: /Explored 1 file, 1 search/i });
    expect(toggle.getAttribute("aria-expanded")).toBe("false");
    expect(screen.getByText("All done.")).toBeTruthy();

    fireEvent.click(toggle);
    expect(toggle.getAttribute("aria-expanded")).toBe("true");
  });
});
