import { memo, useMemo, useState } from "react";
import {
  ChevronLeft,
  ChevronRight,
  Cpu,
  ExternalLink,
  FileCode2,
  FileDiff,
  Folder,
  FolderOpen,
  GitBranch,
  Layers,
  ListChecks,
  RefreshCw,
  Terminal,
  X,
} from "lucide-react";
import { isToolPart } from "@sarchauhan/protocol";
import { api } from "./api";
import { ArtifactsPanel } from "./artifacts/Panel";
import type { Row } from "./events";
import type { Workspace } from "./frames";
import type {
  WorkspaceChanges,
  WorkspaceFileContent,
  WorkspaceFileNode,
  WorkspaceFileTree,
} from "./useWorkspaceData";

export type RailSection =
  | null
  | "environment"
  | "files"
  | "changes"
  | "terminal"
  | "artifacts"
  | "plan";

type TerminalEntry = {
  id: string;
  command: string;
  output: string;
  exitCode?: number;
  failed: boolean;
};

function extractTerminals(rows: Row[]): TerminalEntry[] {
  const entries: TerminalEntry[] = [];
  for (const row of rows) {
    for (const part of row.parts) {
      if (!isToolPart(part) || part.toolName !== "bash") continue;
      const input = (part.input ?? {}) as Record<string, unknown>;
      const outputObj = (part.output ?? {}) as Record<string, unknown>;
      const command = typeof input.command === "string" ? input.command : "bash";
      const output =
        typeof outputObj.output === "string"
          ? outputObj.output
          : typeof part.output === "string"
            ? part.output
            : "";
      const exitCode =
        typeof outputObj.exitCode === "number" ? outputObj.exitCode : undefined;
      entries.push({
        id: part.toolCallId,
        command,
        output,
        exitCode,
        failed: part.state === "output-error" || (exitCode !== undefined && exitCode !== 0),
      });
    }
  }
  return entries.reverse();
}

function FileTreeItem({
  node,
  depth,
  selectedPath,
  onPick,
}: {
  node: WorkspaceFileNode;
  depth: number;
  selectedPath: string;
  onPick: (path: string) => void;
}) {
  const [open, setOpen] = useState(depth < 1);
  const isDir = node.kind === "directory";
  return (
    <li>
      <button
        type="button"
        className="rail-tree-row"
        data-selected={selectedPath === node.path || undefined}
        style={{ paddingLeft: `${depth * 12 + 8}px` }}
        onClick={() => (isDir ? setOpen((v) => !v) : onPick(node.path))}
      >
        <span className="rail-tree-chevron" data-open={open || undefined} data-hidden={!isDir || undefined}>
          <ChevronRight size={12} />
        </span>
        {isDir ? (
          open ? <FolderOpen size={13} /> : <Folder size={13} />
        ) : (
          <FileCode2 size={13} />
        )}
        <span className="rail-tree-name">{node.name}</span>
        {node.status && (
          <span className="rail-tree-status" data-status={node.status}>
            {node.status[0].toUpperCase()}
          </span>
        )}
      </button>
      {isDir && open && node.children?.length ? (
        <ul className="rail-tree-group">
          {node.children.map((child) => (
            <FileTreeItem
              key={child.path}
              node={child}
              depth={depth + 1}
              selectedPath={selectedPath}
              onPick={onPick}
            />
          ))}
        </ul>
      ) : null}
    </li>
  );
}

export const RightRail = memo(function RightRail({
  open,
  section,
  workspace,
  model,
  selectedSession,
  artifactRevision,
  rows,
  changes,
  files,
  onSelectSection,
  onOpenDiffModal,
  onClose,
  onRefreshWorkspace,
}: {
  open: boolean;
  section: RailSection;
  workspace: Workspace | null;
  model: string;
  selectedSession: string;
  artifactRevision: number;
  rows: Row[];
  changes: WorkspaceChanges | null;
  files: WorkspaceFileTree | null;
  onSelectSection: (section: RailSection) => void;
  onOpenDiffModal: (path?: string) => void;
  onClose: () => void;
  onRefreshWorkspace: () => void;
}) {
  const [pickedFile, setPickedFile] = useState<WorkspaceFileContent | null>(null);
  const [fileError, setFileError] = useState("");

  const terminals = useMemo(() => extractTerminals(rows), [rows]);
  const toolSteps = useMemo(() => {
    const items: { id: string; name: string; done: boolean; failed: boolean }[] = [];
    for (const row of rows) {
      for (const part of row.parts) {
        if (!isToolPart(part)) continue;
        items.push({
          id: part.toolCallId,
          name: part.toolName,
          done: part.state === "output-available",
          failed: part.state === "output-error",
        });
      }
    }
    return items;
  }, [rows]);

  if (!open) return null;

  const openFile = (path: string) => {
    setFileError("");
    api<WorkspaceFileContent>(`workspace/file?path=${encodeURIComponent(path)}`)
      .then((res) => setPickedFile(res))
      .catch((err: unknown) => setFileError(String(err)));
  };

  const hasChanges = (changes?.files.length ?? 0) > 0;

  return (
    <aside
      className="right-rail"
      data-expanded={section !== null || undefined}
      aria-label="Workspace inspector"
    >
      {section === null ? (
        <div className="rail-menu">
          <div className="rail-menu-head">
            <span className="rail-menu-place" title={workspace?.path}>
              {workspace ? `On ${workspace.name}` : "Workspace"}
            </span>
            <button
              type="button"
              className="rail-icon-btn"
              aria-label="Refresh workspace"
              title="Refresh workspace"
              onClick={onRefreshWorkspace}
            >
              <RefreshCw size={13} />
            </button>
          </div>
          <nav className="rail-nav" aria-label="Workspace tools">
            <button
              type="button"
              className="rail-nav-item"
              onClick={() => onSelectSection("environment")}
            >
              <Cpu size={14} aria-hidden="true" />
              <span>Environment</span>
            </button>
            <button
              type="button"
              className="rail-nav-item"
              onClick={() => onSelectSection("files")}
            >
              <FileCode2 size={14} aria-hidden="true" />
              <span>Files</span>
            </button>
            <button
              type="button"
              className="rail-nav-item"
              onClick={() => onSelectSection("changes")}
            >
              <FileDiff size={14} aria-hidden="true" />
              <span>Changes</span>
              {hasChanges && changes && (
                <span className="rail-nav-stats">
                  {changes.total_added > 0 && (
                    <span className="stat-add">+{changes.total_added}</span>
                  )}
                  {changes.total_removed > 0 && (
                    <span className="stat-del">−{changes.total_removed}</span>
                  )}
                </span>
              )}
            </button>
            {workspace?.branch && (
              <button
                type="button"
                className="rail-nav-item rail-nav-branch"
                onClick={() => onOpenDiffModal()}
                title={workspace.branch}
              >
                <GitBranch size={14} aria-hidden="true" />
                <span>{workspace.branch}</span>
              </button>
            )}
            <button
              type="button"
              className="rail-nav-item"
              onClick={() => onSelectSection("terminal")}
            >
              <Terminal size={14} aria-hidden="true" />
              <span>Terminal</span>
              {terminals.length > 0 && (
                <span className="rail-nav-count">{terminals.length}</span>
              )}
            </button>
            {selectedSession && (
              <button
                type="button"
                className="rail-nav-item"
                onClick={() => onSelectSection("artifacts")}
              >
                <Layers size={14} aria-hidden="true" />
                <span>Artifacts</span>
              </button>
            )}
            <button
              type="button"
              className="rail-nav-item"
              onClick={() => onSelectSection("plan")}
            >
              <ListChecks size={14} aria-hidden="true" />
              <span>Activity</span>
              {toolSteps.length > 0 && (
                <span className="rail-nav-count">{toolSteps.length}</span>
              )}
            </button>
          </nav>
        </div>
      ) : section === "artifacts" && selectedSession ? (
        <div className="rail-detail">
          <div className="rail-detail-bar">
            <button
              type="button"
              className="rail-back-btn"
              onClick={() => onSelectSection(null)}
            >
              <ChevronLeft size={14} />
              <span>Artifacts</span>
            </button>
            <button
              type="button"
              className="rail-icon-btn"
              aria-label="Close inspector"
              onClick={onClose}
            >
              <X size={14} />
            </button>
          </div>
          <ArtifactsPanel
            sessionId={selectedSession}
            revision={artifactRevision}
            onClose={() => onSelectSection(null)}
          />
        </div>
      ) : (
        <div className="rail-detail">
          <header className="rail-detail-bar">
            <button
              type="button"
              className="rail-back-btn"
              onClick={() => onSelectSection(null)}
            >
              <ChevronLeft size={14} />
              <span className="rail-detail-title">{section}</span>
            </button>
            <div className="rail-detail-actions">
              {section === "changes" && hasChanges && (
                <button
                  type="button"
                  className="rail-open-modal-btn"
                  onClick={() => onOpenDiffModal()}
                >
                  <span>Full diff</span>
                  <ExternalLink size={12} />
                </button>
              )}
              <button
                type="button"
                className="rail-icon-btn"
                aria-label="Refresh workspace"
                onClick={onRefreshWorkspace}
              >
                <RefreshCw size={13} />
              </button>
              <button
                type="button"
                className="rail-icon-btn"
                aria-label="Close inspector"
                onClick={onClose}
              >
                <X size={14} />
              </button>
            </div>
          </header>

          <div className="rail-detail-body">
            {section === "environment" && (
              <dl className="rail-kv">
                <div>
                  <dt>Workspace</dt>
                  <dd title={workspace?.path}>{workspace?.display || workspace?.name || "—"}</dd>
                </div>
                <div>
                  <dt>Branch</dt>
                  <dd>{workspace?.branch || "—"}</dd>
                </div>
                <div>
                  <dt>Model</dt>
                  <dd>{model || "—"}</dd>
                </div>
                <div>
                  <dt>Changed files</dt>
                  <dd>{changes?.files.length ?? 0}</dd>
                </div>
              </dl>
            )}

            {section === "files" && (
              <div className="rail-files">
                {files?.nodes.length ? (
                  <ul className="rail-tree-group">
                    {files.nodes.map((node) => (
                      <FileTreeItem
                        key={node.path}
                        node={node}
                        depth={0}
                        selectedPath={pickedFile?.path ?? ""}
                        onPick={openFile}
                      />
                    ))}
                  </ul>
                ) : (
                  <p className="rail-empty">No workspace files available.</p>
                )}
                {fileError && <p className="rail-error">{fileError}</p>}
                {pickedFile && (
                  <div className="rail-file-preview">
                    <div className="rail-file-preview-head">
                      <span>{pickedFile.path}</span>
                      <button
                        type="button"
                        className="rail-icon-btn"
                        aria-label="Close file preview"
                        onClick={() => setPickedFile(null)}
                      >
                        <X size={12} />
                      </button>
                    </div>
                    <pre className="rail-file-code">{pickedFile.content}</pre>
                  </div>
                )}
              </div>
            )}

            {section === "changes" && (
              <div className="rail-changes">
                {changes?.files.length ? (
                  <ul className="rail-changes-list">
                    {changes.files.map((file) => (
                      <li key={file.path}>
                        <button
                          type="button"
                          className="rail-change-row"
                          onClick={() => onOpenDiffModal(file.path)}
                        >
                          <span className="rail-tree-status" data-status={file.status}>
                            {file.status[0].toUpperCase()}
                          </span>
                          <span className="rail-change-path" title={file.path}>
                            {file.path}
                          </span>
                          <span className="rail-nav-stats">
                            {file.added > 0 && <span className="stat-add">+{file.added}</span>}
                            {file.removed > 0 && <span className="stat-del">−{file.removed}</span>}
                          </span>
                        </button>
                      </li>
                    ))}
                  </ul>
                ) : (
                  <p className="rail-empty">Working tree is clean.</p>
                )}
              </div>
            )}

            {section === "terminal" && (
              <div className="rail-terminals">
                {terminals.length ? (
                  terminals.map((term) => (
                    <div key={term.id} className="rail-term-card" data-failed={term.failed || undefined}>
                      <div className="rail-term-cmd">
                        <code>$ {term.command}</code>
                        {term.exitCode !== undefined && (
                          <span className="rail-term-exit">exit {term.exitCode}</span>
                        )}
                      </div>
                      {term.output && <pre className="rail-term-out">{term.output}</pre>}
                    </div>
                  ))
                ) : (
                  <p className="rail-empty">No terminal commands run in this session yet.</p>
                )}
              </div>
            )}

            {section === "plan" && (
              <div className="rail-activity">
                {toolSteps.length ? (
                  <ol className="rail-activity-list">
                    {toolSteps.map((step) => (
                      <li
                        key={step.id}
                        className="rail-activity-item"
                        data-status={step.failed ? "failed" : step.done ? "done" : "running"}
                      >
                        <span className="rail-activity-dot" aria-hidden="true" />
                        <span>{step.name}</span>
                      </li>
                    ))}
                  </ol>
                ) : (
                  <p className="rail-empty">Tool calls and steps appear here as the agent works.</p>
                )}
              </div>
            )}
          </div>
        </div>
      )}
    </aside>
  );
});
