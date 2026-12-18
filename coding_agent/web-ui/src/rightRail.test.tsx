// @vitest-environment jsdom
import { afterEach, expect, it, vi } from "vitest";
import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { ChangesCard } from "./ChangesCard";
import { DiffModal } from "./DiffModal";
import { RightRail } from "./RightRail";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

it("renders ChangesCard with minimize, show more/less, and review callback", () => {
  const onReview = vi.fn();
  const files = [
    { path: "bench/__init__.py", status: "added" as const, added: 1, removed: 0, diff: "" },
    { path: "bench/patch.py", status: "modified" as const, added: 78, removed: 0, diff: "" },
    { path: "bench/cli.py", status: "modified" as const, added: 200, removed: 1, diff: "" },
    { path: "bench/config.toml", status: "modified" as const, added: 7, removed: 0, diff: "" },
    { path: "bench/extra.py", status: "added" as const, added: 12, removed: 0, diff: "" },
  ];
  render(<ChangesCard files={files} onReview={onReview} />);
  expect(screen.getByText("5 files changed")).toBeTruthy();
  expect(screen.getByText("cli.py")).toBeTruthy();
  expect(screen.queryByText("extra.py")).toBeNull();

  fireEvent.click(screen.getByRole("button", { name: /Show 1 more/ }));
  expect(screen.getByText("extra.py")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Show less" }));
  expect(screen.queryByText("extra.py")).toBeNull();

  fireEvent.click(screen.getByRole("button", { name: /5 files changed/ }));
  expect(screen.queryByText("cli.py")).toBeNull();

  fireEvent.click(screen.getByRole("button", { name: "Review" }));
  expect(onReview).toHaveBeenCalledTimes(1);
});

it("renders DiffModal with Unified and Split views", () => {
  const onClose = vi.fn();
  render(
    <DiffModal
      open
      branch="feat/ui"
      files={[
        {
          path: "src/app.tsx",
          status: "modified",
          added: 1,
          removed: 1,
          diff: "diff --git a/src/app.tsx b/src/app.tsx\n--- a/src/app.tsx\n+++ b/src/app.tsx\n@@ -1 +1 @@\n-oldLine()\n+newLine()\n",
        },
      ]}
      onClose={onClose}
    />,
  );
  expect(screen.getByRole("dialog", { name: "Review changes" })).toBeTruthy();
  expect(screen.getByText("newLine()")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: "Split" }));
  expect(screen.getByText("oldLine()")).toBeTruthy();
  expect(screen.getByText("newLine()")).toBeTruthy();
  expect(screen.queryByLabelText("Changed files")).toBeNull();

  fireEvent.click(screen.getByRole("button", { name: "Show file list" }));
  expect(screen.getByLabelText("Changed files")).toBeTruthy();
});

it("renders RightRail menu items without Automations and opens DiffModal on file click", () => {
  const onSelectSection = vi.fn();
  const onOpenDiffModal = vi.fn();
  const changes = {
    branch: "feat/bench-harbor",
    total_added: 882,
    total_removed: 1,
    files: [
      {
        path: "bench/cli.py",
        status: "modified" as const,
        added: 882,
        removed: 1,
        diff: "@@ -1 +1 @@\n-old\n+new",
      },
    ],
  };
  const { rerender } = render(
    <RightRail
      open
      section={null}
      workspace={{ path: "/repo/symphony", display: "~/symphony", name: "symphony", branch: "feat/bench-harbor" }}
      model="anthropic:claude-sonnet-5"
      selectedSession="s-1"
      artifactRevision={0}
      rows={[]}
      changes={changes}
      files={{ root: "symphony", nodes: [{ name: "README.md", path: "README.md", kind: "file" }] }}
      onSelectSection={onSelectSection}
      onOpenDiffModal={onOpenDiffModal}
      onClose={vi.fn()}
      onRefreshWorkspace={vi.fn()}
    />,
  );
  expect(screen.getByText("On symphony")).toBeTruthy();
  expect(screen.getByText("+882")).toBeTruthy();
  expect(screen.queryByText(/Automations/i)).toBeNull();

  rerender(
    <RightRail
      open
      section="changes"
      workspace={{ path: "/repo/symphony", display: "~/symphony", name: "symphony", branch: "feat/bench-harbor" }}
      model="anthropic:claude-sonnet-5"
      selectedSession="s-1"
      artifactRevision={0}
      rows={[]}
      changes={changes}
      files={null}
      onSelectSection={onSelectSection}
      onOpenDiffModal={onOpenDiffModal}
      onClose={vi.fn()}
      onRefreshWorkspace={vi.fn()}
    />,
  );
  fireEvent.click(screen.getByText("bench/cli.py"));
  expect(onOpenDiffModal).toHaveBeenCalledWith("bench/cli.py");
});
