import { useState } from "react";
import { ChevronDown, ChevronUp, FileCode2, FileCog, FileJson, FileText } from "lucide-react";
import type { WorkspaceChangeFile } from "./useWorkspaceData";

const INITIAL_SHOW = 4;

function FileIcon({ path }: { path: string }) {
  if (path.endsWith(".json")) return <FileJson size={14} aria-hidden="true" />;
  if (path.endsWith(".toml") || path.endsWith(".yaml") || path.endsWith(".yml"))
    return <FileCog size={14} aria-hidden="true" />;
  if (path.endsWith(".md") || path.endsWith(".txt"))
    return <FileText size={14} aria-hidden="true" />;
  return <FileCode2 size={14} aria-hidden="true" />;
}

export function ChangesCard({
  files,
  onReview,
}: {
  files: WorkspaceChangeFile[];
  onReview: (path?: string) => void;
}) {
  const [minimized, setMinimized] = useState(false);
  const [expanded, setExpanded] = useState(false);
  if (!files.length) return null;

  const totalAdded = files.reduce((sum, f) => sum + f.added, 0);
  const totalRemoved = files.reduce((sum, f) => sum + f.removed, 0);
  const visible = expanded ? files : files.slice(0, INITIAL_SHOW);
  const hiddenCount = files.length - visible.length;

  return (
    <section
      className="changes-card"
      data-minimized={minimized || undefined}
      aria-label="Changed files summary"
    >
      <header className="changes-card-head">
        <button
          type="button"
          className="changes-card-toggle"
          aria-expanded={!minimized}
          onClick={() => setMinimized((v) => !v)}
        >
          {minimized ? <ChevronDown size={14} /> : <ChevronUp size={14} />}
          <span>
            {files.length} {files.length === 1 ? "file" : "files"} changed
          </span>
          {minimized && (
            <span className="changes-card-stats">
              {totalAdded > 0 && <span className="stat-add">+{totalAdded}</span>}
              {totalRemoved > 0 && <span className="stat-del">−{totalRemoved}</span>}
            </span>
          )}
        </button>
        <button
          type="button"
          className="changes-card-review"
          onClick={() => onReview()}
        >
          Review
        </button>
      </header>
      {!minimized && (
        <>
          <ul className="changes-card-list">
            {visible.map((file) => (
              <li key={file.path}>
                <button
                  type="button"
                  className="changes-card-row"
                  onClick={() => onReview(file.path)}
                  title={file.path}
                >
                  <span className="changes-card-icon">
                    <FileIcon path={file.path} />
                  </span>
                  <span className="changes-card-name">
                    {file.path.split("/").at(-1) || file.path}
                  </span>
                  <span className="changes-card-dir">
                    {file.path.includes("/")
                      ? file.path.slice(0, file.path.lastIndexOf("/"))
                      : ""}
                  </span>
                  <span className="changes-card-stats">
                    {file.added > 0 && <span className="stat-add">+{file.added}</span>}
                    {file.removed > 0 && <span className="stat-del">−{file.removed}</span>}
                  </span>
                </button>
              </li>
            ))}
          </ul>
          {files.length > INITIAL_SHOW && (
            <button
              type="button"
              className="changes-card-more"
              onClick={() => setExpanded((v) => !v)}
            >
              {expanded ? "Show less" : `… Show ${hiddenCount} more`}
            </button>
          )}
        </>
      )}
    </section>
  );
}
