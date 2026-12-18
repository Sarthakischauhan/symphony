import { useEffect, useState } from "react";
import { createPortal } from "react-dom";
import { X } from "lucide-react";
import { api } from "./api";
import type { ContextGauge, UsageBreakdown } from "./events";

export function tokens(value: number) {
  const scaled = (n: number, unit: string) =>
    `${Number.isInteger(Math.round(n * 10) / 10) ? Math.round(n) : (Math.round(n * 10) / 10).toFixed(1)}${unit}`;
  if (value >= 1_000_000) return scaled(value / 1_000_000, "m");
  if (value >= 1000) return scaled(value / 1000, "k");
  return String(value);
}

export type Level = "low" | "warning" | "critical";

export const level = (fraction: number): Level =>
  fraction > 0.85 ? "critical" : fraction >= 0.6 ? "warning" : "low";

const RADIUS = 6;
const CIRCUMFERENCE = 2 * Math.PI * RADIUS;

type ContextCategory = {
  role: string;
  label: string;
  tokens: number;
};

type SessionContextReport = {
  available: boolean;
  used?: number;
  limit?: number | null;
  categories?: ContextCategory[];
  skills?: string[];
  plugins?: string[];
  tool_count?: number;
};

const ROLE_COLORS: Record<string, string> = {
  system: "var(--sym-ink-muted)",
  user: "var(--sym-accent)",
  assistant: "var(--sym-warning)",
  tool: "var(--sym-success)",
  skills: "var(--sym-purple)",
  schemas: "#e08b68",
  input: "var(--sym-accent)",
  output: "var(--sym-warning)",
  reasoning: "var(--sym-purple)",
};

function buildCells(categories: ContextCategory[], limit: number): (string | null)[] {
  if (limit <= 0) return Array(100).fill(null);
  const boundaries: { end: number; role: string }[] = [];
  let acc = 0;
  for (const cat of categories) {
    if (cat.tokens > 0) {
      acc += cat.tokens;
      boundaries.push({ end: Math.min(100, Math.round((acc * 100) / limit)), role: cat.role });
    }
  }
  const cells: (string | null)[] = [];
  for (let i = 0; i < 100; i++) {
    const match = boundaries.find((b) => i < b.end);
    cells.push(match ? match.role : null);
  }
  return cells;
}

export function ContextMeter({
  context,
  usage,
  sessionId,
}: {
  context: ContextGauge | null;
  usage: UsageBreakdown | null;
  sessionId?: string;
}) {
  const [open, setOpen] = useState(false);
  const [report, setReport] = useState<SessionContextReport | null>(null);
  const [loading, setLoading] = useState(false);

  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setOpen(false);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open]);

  useEffect(() => {
    if (!open || !sessionId) {
      setReport(null);
      return;
    }
    let cancelled = false;
    setLoading(true);
    api<SessionContextReport>(`sessions/${encodeURIComponent(sessionId)}/context`)
      .then((data) => {
        if (!cancelled) setReport(data);
      })
      .catch(() => {
        if (!cancelled) setReport({ available: false });
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [open, sessionId]);

  if (!context?.limit) return null;
  const fraction = Math.min(1, context.used / context.limit);
  const tone = level(fraction);
  const summary = `${tokens(context.used)} / ${tokens(context.limit)}`;
  const rows: [string, number | undefined][] = [
    ["Input", usage?.input],
    ["Output", usage?.output],
    ["Reasoning", usage?.reasoning],
  ];

  const liveCategories =
    report?.available && report.categories?.length
      ? report.categories.filter((c) => c.tokens > 0)
      : null;

  const fallbackCategories: ContextCategory[] = [
    ...(usage?.input ? [{ role: "input", label: "Input", tokens: usage.input }] : []),
    ...(usage?.output ? [{ role: "output", label: "Output", tokens: usage.output }] : []),
    ...(usage?.reasoning ? [{ role: "reasoning", label: "Reasoning", tokens: usage.reasoning }] : []),
  ];
  const modalUsed = report?.available && typeof report.used === "number" ? report.used : context.used;
  const modalLimit =
    report?.available && typeof report.limit === "number" && report.limit > 0
      ? report.limit
      : context.limit;
  const categories =
    liveCategories ??
    (fallbackCategories.length
      ? fallbackCategories
      : [{ role: "user", label: "Conversation", tokens: modalUsed }]);
  const remaining = Math.max(modalLimit - modalUsed, 0);
  const pct = modalLimit > 0 ? (modalUsed / modalLimit) * 100 : 0;
  const cells = buildCells(categories, modalLimit);

  return (
    <>
      <button
        type="button"
        className="context-meter"
        data-level={tone}
        aria-label={`Context ${Math.round(fraction * 100)}% full, ${summary} tokens`}
        aria-haspopup="dialog"
        aria-expanded={open}
        onClick={() => setOpen(true)}
      >
        <svg className="context-ring" viewBox="0 0 16 16" aria-hidden="true">
          <circle cx="8" cy="8" r={RADIUS} className="context-ring-track" />
          <circle
            cx="8"
            cy="8"
            r={RADIUS}
            className="context-ring-fill"
            strokeDasharray={CIRCUMFERENCE}
            strokeDashoffset={CIRCUMFERENCE * (1 - fraction)}
          />
        </svg>
        <span className="context-text">{summary}</span>
        <div className="context-popover" role="tooltip">
          <div className="context-popover-head">
            <span className="context-percent">{Math.round(fraction * 100)}% full</span>
            <span className="context-total">{summary}</span>
          </div>
          <div className="context-bar" aria-hidden="true">
            <span style={{ width: `${fraction * 100}%` }} />
          </div>
          {rows.some(([, value]) => value !== undefined) && (
            <dl className="context-rows">
              {rows.map(([label, value]) =>
                value === undefined ? null : (
                  <div key={label}>
                    <dt>{label}</dt>
                    <dd>{tokens(value)}</dd>
                  </div>
                ),
              )}
            </dl>
          )}
        </div>
      </button>

      {open &&
        createPortal(
          <div
            className="context-modal-backdrop"
            role="presentation"
            onClick={(e) => {
              if (e.target === e.currentTarget) setOpen(false);
            }}
          >
            <div
              className="context-modal"
              role="dialog"
              aria-modal="true"
              aria-label="Context"
            >
              <header className="context-modal-head">
                <div className="context-modal-title-group">
                  <strong>Context</strong>
                  <span className="context-modal-sub">
                    {tokens(modalUsed)} of {tokens(modalLimit)} tokens used
                  </span>
                </div>
                <button
                  type="button"
                  className="context-modal-close"
                  aria-label="Close context"
                  onClick={() => setOpen(false)}
                >
                  <X size={15} />
                </button>
              </header>

              <div className="context-modal-body">
                <div className="context-card">
                  <div className="context-card-head">
                    <span className="context-card-pct">{pct.toFixed(1)}% used</span>
                    <span className="context-card-total">
                      {modalUsed.toLocaleString()} / {modalLimit.toLocaleString()} tokens
                    </span>
                  </div>

                  <div
                    className="context-grid"
                    role="img"
                    aria-label={`Context usage grid: ${pct.toFixed(1)}% used`}
                  >
                    {cells.map((role, idx) => (
                      <span
                        key={idx}
                        className="context-cell"
                        data-filled={role ? "true" : "false"}
                        style={
                          role
                            ? { background: ROLE_COLORS[role] ?? "var(--sym-accent)" }
                            : undefined
                        }
                      />
                    ))}
                  </div>

                  <ul className="context-breakdown">
                    {categories.map((cat) => (
                      <li key={cat.role} className="context-breakdown-row">
                        <span className="context-breakdown-left">
                          <span
                            className="context-swatch"
                            style={{
                              background: ROLE_COLORS[cat.role] ?? "var(--sym-ink-muted)",
                            }}
                          />
                          <span className="context-breakdown-label">{cat.label}</span>
                        </span>
                        <span className="context-breakdown-right">
                          <span className="context-breakdown-val">
                            {cat.tokens.toLocaleString()}
                          </span>
                          <span className="context-breakdown-pct">
                            {modalLimit > 0 ? ((cat.tokens / modalLimit) * 100).toFixed(1) : "0.0"}%
                          </span>
                        </span>
                      </li>
                    ))}
                    <li className="context-breakdown-row context-breakdown-remaining">
                      <span className="context-breakdown-left">
                        <span className="context-swatch context-swatch-empty" />
                        <span className="context-breakdown-label">Remaining</span>
                      </span>
                      <span className="context-breakdown-right">
                        <span className="context-breakdown-val">
                          {remaining.toLocaleString()}
                        </span>
                        <span className="context-breakdown-pct">
                          {modalLimit > 0 ? ((remaining / modalLimit) * 100).toFixed(1) : "0.0"}%
                        </span>
                      </span>
                    </li>
                  </ul>
                </div>

                {loading && (
                  <p className="context-modal-note">Loading live breakdown…</p>
                )}

                {report?.available && (
                  <>
                    <div className="context-modal-section">
                      <div className="context-modal-section-head">
                        <span>Skills</span>
                        <span className="context-modal-count">
                          {report.skills?.length ?? 0}
                        </span>
                      </div>
                      {report.skills?.length ? (
                        <div className="context-pill-list">
                          {report.skills.map((skill) => (
                            <span key={skill} className="context-pill">
                              {skill}
                            </span>
                          ))}
                        </div>
                      ) : (
                        <p className="context-modal-note">None listed</p>
                      )}
                    </div>

                    {!!report.plugins?.length && (
                      <div className="context-modal-section">
                        <div className="context-modal-section-head">
                          <span>Plugins</span>
                          <span className="context-modal-count">
                            {report.plugins.length}
                          </span>
                        </div>
                        <div className="context-pill-list">
                          {report.plugins.map((plugin) => (
                            <span key={plugin} className="context-pill">
                              {plugin}
                            </span>
                          ))}
                        </div>
                      </div>
                    )}

                    <p className="context-modal-foot">
                      {report.tool_count ?? 0} tool schemas · estimated usage
                    </p>
                  </>
                )}
              </div>
            </div>
          </div>,
          document.body,
        )}
    </>
  );
}
