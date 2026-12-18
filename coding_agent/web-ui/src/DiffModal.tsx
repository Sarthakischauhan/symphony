import { useEffect, useMemo, useState } from "react";
import { Check, Columns2, Copy, FileCode2, PanelLeft, Rows2, Search, X } from "lucide-react";
import type { WorkspaceChangeFile } from "./useWorkspaceData";

type ParsedDiffLine = {
  kind: "hunk" | "add" | "del" | "ctx";
  oldLine: number | null;
  newLine: number | null;
  text: string;
};

type SplitRow = {
  left: ParsedDiffLine | null;
  right: ParsedDiffLine | null;
};

function parseUnifiedDiff(diff: string): ParsedDiffLine[] {
  if (!diff) return [];
  const out: ParsedDiffLine[] = [];
  let oldNum = 0;
  let newNum = 0;
  for (const raw of diff.split("\n")) {
    if (
      raw.startsWith("diff --git ") ||
      raw.startsWith("index ") ||
      raw.startsWith("new file mode") ||
      raw.startsWith("deleted file mode") ||
      raw.startsWith("--- ") ||
      raw.startsWith("+++ ")
    ) {
      continue;
    }
    const hunk = /^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@/.exec(raw);
    if (hunk) {
      oldNum = Number(hunk[1]);
      newNum = Number(hunk[2]);
      out.push({ kind: "hunk", oldLine: null, newLine: null, text: raw });
      continue;
    }
    if (raw.startsWith("+")) {
      out.push({ kind: "add", oldLine: null, newLine: newNum++, text: raw.slice(1) });
    } else if (raw.startsWith("-")) {
      out.push({ kind: "del", oldLine: oldNum++, newLine: null, text: raw.slice(1) });
    } else if (raw.startsWith(" ")) {
      out.push({ kind: "ctx", oldLine: oldNum++, newLine: newNum++, text: raw.slice(1) });
    }
  }
  return out;
}

function toSplitRows(lines: ParsedDiffLine[]): SplitRow[] {
  const rows: SplitRow[] = [];
  let i = 0;
  while (i < lines.length) {
    const cur = lines[i];
    if (cur.kind === "hunk" || cur.kind === "ctx") {
      rows.push({ left: cur, right: cur });
      i += 1;
      continue;
    }
    const dels: ParsedDiffLine[] = [];
    const adds: ParsedDiffLine[] = [];
    while (i < lines.length && lines[i].kind === "del") {
      dels.push(lines[i++]);
    }
    while (i < lines.length && lines[i].kind === "add") {
      adds.push(lines[i++]);
    }
    const count = Math.max(dels.length, adds.length);
    for (let k = 0; k < count; k++) {
      rows.push({ left: dels[k] ?? null, right: adds[k] ?? null });
    }
  }
  return rows;
}

export function DiffModal({
  open,
  files,
  initialPath,
  branch,
  onClose,
}: {
  open: boolean;
  files: WorkspaceChangeFile[];
  initialPath?: string;
  branch?: string;
  onClose: () => void;
}) {
  const [selectedPath, setSelectedPath] = useState(initialPath || "");
  const [query, setQuery] = useState("");
  const [statusFilter, setStatusFilter] = useState<"all" | "added" | "modified" | "deleted">("all");
  const [mode, setMode] = useState<"unified" | "split">("unified");
  const [sidebarOpen, setSidebarOpen] = useState(true);
  const [copied, setCopied] = useState(false);

  const selectMode = (next: "unified" | "split") => {
    setMode(next);
    setSidebarOpen(next === "unified");
  };

  useEffect(() => {
    if (open && initialPath) setSelectedPath(initialPath);
  }, [open, initialPath]);

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    return files.filter((f) => {
      if (statusFilter !== "all" && f.status !== statusFilter) return false;
      if (q && !f.path.toLowerCase().includes(q)) return false;
      return true;
    });
  }, [files, query, statusFilter]);

  const active =
    filtered.find((f) => f.path === selectedPath) ??
    files.find((f) => f.path === selectedPath) ??
    filtered[0] ??
    files[0];

  useEffect(() => {
    if (!open) return;
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        onClose();
        return;
      }
      if (
        document.activeElement?.tagName === "INPUT" ||
        !filtered.length
      ) {
        return;
      }
      if (event.key === "j" || event.key === "ArrowDown") {
        event.preventDefault();
        const idx = filtered.findIndex((f) => f.path === active?.path);
        const next = filtered[(idx + 1) % filtered.length];
        if (next) setSelectedPath(next.path);
      } else if (event.key === "k" || event.key === "ArrowUp") {
        event.preventDefault();
        const idx = filtered.findIndex((f) => f.path === active?.path);
        const next = filtered[(idx - 1 + filtered.length) % filtered.length];
        if (next) setSelectedPath(next.path);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open, onClose, filtered, active?.path]);

  const parsed = useMemo(() => parseUnifiedDiff(active?.diff ?? ""), [active?.diff]);
  const splitRows = useMemo(
    () => (mode === "split" ? toSplitRows(parsed) : []),
    [mode, parsed],
  );

  if (!open) return null;

  const copyDiff = () => {
    if (!active?.diff) return;
    void navigator.clipboard?.writeText(active.diff);
    setCopied(true);
    window.setTimeout(() => setCopied(false), 1500);
  };

  return (
    <div
      className="diff-modal-backdrop"
      role="presentation"
      onClick={(event) => {
        if (event.target === event.currentTarget) onClose();
      }}
    >
      <div
        className="diff-modal"
        role="dialog"
        aria-modal="true"
        aria-label="Review changes"
      >
        <header className="diff-modal-head">
          <div className="diff-modal-title">
            <button
              type="button"
              className="diff-modal-close"
              aria-label={sidebarOpen ? "Hide file list" : "Show file list"}
              title={sidebarOpen ? "Hide file list" : "Show file list"}
              aria-pressed={sidebarOpen}
              onClick={() => setSidebarOpen((v) => !v)}
            >
              <PanelLeft size={15} />
            </button>
            <strong>Review changes</strong>
            <span className="diff-modal-sub">
              {files.length} {files.length === 1 ? "file" : "files"}
              {branch ? ` · ${branch}` : ""}
            </span>
          </div>
          <div className="diff-modal-actions">
            <div className="diff-mode-toggle" role="group" aria-label="Diff layout">
              <button
                type="button"
                aria-pressed={mode === "unified"}
                data-active={mode === "unified" || undefined}
                onClick={() => selectMode("unified")}
              >
                <Rows2 size={13} />
                <span>Unified</span>
              </button>
              <button
                type="button"
                aria-pressed={mode === "split"}
                data-active={mode === "split" || undefined}
                onClick={() => selectMode("split")}
              >
                <Columns2 size={13} />
                <span>Split</span>
              </button>
            </div>
            {active?.diff && (
              <button type="button" className="diff-modal-btn" onClick={copyDiff}>
                {copied ? <Check size={13} /> : <Copy size={13} />}
                <span>{copied ? "Copied" : "Copy diff"}</span>
              </button>
            )}
            <button
              type="button"
              className="diff-modal-close"
              aria-label="Close diff review"
              onClick={onClose}
            >
              <X size={16} />
            </button>
          </div>
        </header>

        <div
          className="diff-modal-body"
          data-sidebar-open={sidebarOpen ? "true" : "false"}
        >
          {sidebarOpen && (
            <aside className="diff-modal-sidebar" aria-label="Changed files">
            <label className="diff-modal-search">
              <Search size={13} aria-hidden="true" />
              <input
                type="text"
                placeholder="Filter files…"
                value={query}
                onChange={(e) => setQuery(e.target.value)}
              />
            </label>
            <div className="diff-status-pills" role="group" aria-label="Filter by status">
              {(["all", "added", "modified", "deleted"] as const).map((st) => (
                <button
                  key={st}
                  type="button"
                  data-active={statusFilter === st || undefined}
                  onClick={() => setStatusFilter(st)}
                >
                  {st}
                </button>
              ))}
            </div>
            <ul className="diff-modal-files">
              {filtered.map((file) => (
                <li key={file.path}>
                  <button
                    type="button"
                    className="diff-modal-file"
                    data-active={active?.path === file.path || undefined}
                    onClick={() => setSelectedPath(file.path)}
                    title={file.path}
                  >
                    <span className="rail-tree-status" data-status={file.status}>
                      {file.status[0].toUpperCase()}
                    </span>
                    <span className="diff-modal-file-name">
                      {file.path.split("/").at(-1) || file.path}
                    </span>
                    <span className="diff-modal-file-stats">
                      {file.added > 0 && <span className="stat-add">+{file.added}</span>}
                      {file.removed > 0 && <span className="stat-del">−{file.removed}</span>}
                    </span>
                  </button>
                </li>
              ))}
            </ul>
          </aside>
          )}

          <section className="diff-modal-pane" aria-label={active ? `Diff for ${active.path}` : "Diff"}>
            {active ? (
              <>
                <div className="diff-pane-bar">
                  <span className="diff-pane-path">
                    <FileCode2 size={14} aria-hidden="true" />
                    <span>{active.path}</span>
                  </span>
                  <span className="diff-modal-file-stats">
                    {active.added > 0 && <span className="stat-add">+{active.added}</span>}
                    {active.removed > 0 && <span className="stat-del">−{active.removed}</span>}
                  </span>
                </div>
                <div className="diff-pane-scroll">
                  {parsed.length === 0 ? (
                    <p className="diff-pane-empty">Binary file or empty diff.</p>
                  ) : mode === "unified" ? (
                    <table className="diff-table">
                      <tbody>
                        {parsed.map((line, index) => (
                          <tr key={index} className="diff-row" data-kind={line.kind}>
                            <td className="diff-gutter">{line.oldLine ?? ""}</td>
                            <td className="diff-gutter">{line.newLine ?? ""}</td>
                            <td className="diff-sign">
                              {line.kind === "add" ? "+" : line.kind === "del" ? "−" : ""}
                            </td>
                            <td className="diff-code">
                              <code>{line.text || " "}</code>
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  ) : (
                    <table className="diff-table diff-table-split">
                      <tbody>
                        {splitRows.map((row, index) => (
                          <tr key={index} className="diff-row">
                            <td className="diff-gutter" data-kind={row.left?.kind}>
                              {row.left?.oldLine ?? ""}
                            </td>
                            <td className="diff-code" data-kind={row.left?.kind}>
                              <code>{row.left?.text ?? " "}</code>
                            </td>
                            <td className="diff-gutter" data-kind={row.right?.kind}>
                              {row.right?.newLine ?? ""}
                            </td>
                            <td className="diff-code" data-kind={row.right?.kind}>
                              <code>{row.right?.text ?? " "}</code>
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  )}
                </div>
              </>
            ) : (
              <p className="diff-pane-empty">No changed files to review.</p>
            )}
          </section>
        </div>
      </div>
    </div>
  );
}
