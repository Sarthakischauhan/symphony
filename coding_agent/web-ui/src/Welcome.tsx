import { ArrowRight, BookOpen, GitBranch } from "lucide-react";
import type { Workspace } from "./frames";

export function Welcome({
  workspace,
  changedFiles = 0,
  onOpenWorkspace,
  onOpenPalette,
}: {
  workspace?: Workspace | null;
  changedFiles?: number;
  onOpenWorkspace?: () => void;
  onOpenPalette?: () => void;
}) {
  return (
    <section className="welcome" aria-label="Welcome">
      {workspace && onOpenWorkspace ? (
        <button
          type="button"
          className="welcome-banner"
          onClick={onOpenWorkspace}
        >
          <span className="welcome-banner-copy">
            <GitBranch size={14} aria-hidden="true" />
            <span>
              {workspace.name}
              {workspace.branch ? ` · ${workspace.branch}` : ""}
              {changedFiles > 0 ? ` · ${changedFiles} changed` : ""}
            </span>
          </span>
          <ArrowRight size={14} aria-hidden="true" />
        </button>
      ) : (
        <h1 className="welcome-title">What should we work on?</h1>
      )}
      {onOpenPalette && (
        <div className="welcome-card">
          <BookOpen size={16} aria-hidden="true" />
          <div className="welcome-card-copy">
            <strong>Symphony Workspace</strong>
            <span>Inspect files, review diffs, and search threads with ⌘K</span>
          </div>
          <button
            type="button"
            className="welcome-card-action"
            onClick={onOpenPalette}
          >
            Search threads
          </button>
        </div>
      )}
    </section>
  );
}
