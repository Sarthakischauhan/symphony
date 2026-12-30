// @vitest-environment jsdom
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { ChatComposer, ChatContextProvider } from "@sarchauhan/chat";
import type { Session } from "./Sidebar";
import { ThreadMentions, activeMention, completeMention } from "./ThreadMentions";

const session = (id: string, first_message: string, message_count = 2): Session => ({
  session_id: id,
  handle: `${first_message.toLowerCase().replaceAll(" ", "-")}-${id}`,
  first_message,
  updated_at: "2026-10-17T10:00:00Z",
  message_count,
  active: false,
  owned: false,
});
const sessions = [
  session("aaaa1111", "Fix login"),
  session("bbbb2222", "Write docs"),
  session("cccc3333", "Current work"),
  session("dddd4444", "Empty", 0),
];

function setup() {
  const sent: string[] = [];
  const onOpen = vi.fn();
  const adapter = {
    async *sendMessage({ message }: any) {
      sent.push(message.parts.map((part: any) => part.text ?? "").join(""));
    },
  };
  render(
    <ChatContextProvider adapter={adapter as any} defaultThreadId="t" defaultProvider="">
      <ThreadMentions sessions={sessions} selected="cccc3333" onOpen={onOpen}>
        <ChatComposer defaultExpanded inputLabel="Coding task" />
      </ThreadMentions>
    </ChatContextProvider>,
  );
  const input = screen.getByLabelText("Coding task") as HTMLTextAreaElement;
  return { sent, onOpen, input, user: userEvent.setup() };
}
beforeEach(() => {
  Element.prototype.scrollIntoView = vi.fn();
});
afterEach(cleanup);

it("finds the mention at the caret", () => {
  expect(activeMention("see #log", 8)).toEqual({ start: 4, end: 8, query: "log" });
  expect(activeMention("see #login now", 7)).toEqual({ start: 4, end: 10, query: "lo" });
  expect(activeMention("see #log now", 12)).toBeNull();
  expect(activeMention("color:#fff", 10)).toBeNull();
  expect(activeMention("## Heading", 2)).toBeNull();
});

it("replaces the mention and keeps the text around it", () => {
  const text = "see #lo now\nthen";
  expect(completeMention(text, activeMention(text, 7)!, "fix-1")).toEqual({
    text: "see #fix-1 now\nthen",
    caret: 11,
  });
  const line = "#lo\nthen";
  expect(completeMention(line, activeMention(line, 3)!, "fix-1").text).toBe("#fix-1 \nthen");
});

it("lists other threads on # and links the chosen one without sending", async () => {
  const { sent, onOpen, input, user } = setup();
  await user.type(input, "Continue #");
  expect(screen.getAllByRole("option").map((item) => item.textContent)).toEqual([
    expect.stringContaining("Fix login"),
    expect.stringContaining("Write docs"),
  ]);
  expect(onOpen).toHaveBeenCalledTimes(1);
  await user.keyboard("{ArrowDown}{Enter}");
  expect(input.value).toBe("Continue #write-docs-bbbb2222 ");
  expect(screen.queryByRole("listbox")).toBeNull();
  expect(sent).toEqual([]);
  await user.keyboard("please{Enter}");
  await waitFor(() => expect(sent).toEqual(["Continue #write-docs-bbbb2222 please"]));
});

it("filters, picks with the mouse in the middle of a prompt, and keeps typing there", async () => {
  const { input, user } = setup();
  await user.type(input, "Use  then stop");
  await user.type(input, "#log", { initialSelectionStart: 4, initialSelectionEnd: 4 });
  expect(screen.getAllByRole("option")).toHaveLength(1);
  await user.click(screen.getByRole("option"));
  expect(input.value).toBe("Use #fix-login-aaaa1111 then stop");
  await user.keyboard("and ");
  expect(input.value).toBe("Use #fix-login-aaaa1111 and then stop");
});

it("closes on Escape and stays out of the way when nothing matches", async () => {
  const { sent, input, user } = setup();
  await user.type(input, "#");
  expect(screen.getByRole("listbox")).toBeTruthy();
  await user.keyboard("{Escape}");
  expect(screen.queryByRole("listbox")).toBeNull();
  await user.clear(input);
  await user.type(input, "Close #123{Enter}");
  await waitFor(() => expect(sent).toEqual(["Close #123"]));
});
