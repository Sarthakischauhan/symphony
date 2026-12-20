import { memo, useLayoutEffect, useRef, useState, type ReactNode } from "react";
import { Check, ChevronDown, ChevronUp, Copy, Zap } from "lucide-react";
import { MessageContent, useTheme } from "@sarchauhan/chat";
import { isDataPart, isToolPart, type AgentDataPart } from "@sarchauhan/protocol";
import { type Row } from "./events";
import type { Workspace } from "./frames";
import { Welcome } from "./Welcome";

export function ChatRoot({ children }: { children: ReactNode }) {
  const { resolvedTheme } = useTheme();
  return (
    <div className="chat-root workspace" data-theme={resolvedTheme}>
      {children}
    </div>
  );
}

function assistantPlainText(row: Row) {
  return row.parts
    .filter((p) => p.type === "text" && typeof p.text === "string")
    .map((p) => (p as { text: string }).text)
    .join("\n\n")
    .trim();
}

function isToolOnlyRow(row: Row) {
  if (row.role !== "assistant") return false;
  if (assistantPlainText(row)) return false;
  return row.parts.some((p) => isToolPart(p) || p.type === "reasoning");
}

function summarizeWorkRows(rows: Row[]): string {
  let reads = 0;
  let threads = 0;
  let searches = 0;
  let commands = 0;
  let edits = 0;
  let other = 0;
  let thoughts = 0;

  for (const row of rows) {
    for (const part of row.parts) {
      if (part.type === "reasoning") {
        thoughts += 1;
        continue;
      }
      if (!isToolPart(part)) continue;
      const name = part.toolName.toLowerCase();
      if (name === "read_thread") {
        threads += 1;
      } else if (name.includes("read") || name.includes("view") || name.includes("open")) {
        reads += 1;
      } else if (
        name.includes("search") ||
        name.includes("grep") ||
        name.includes("glob") ||
        name.includes("find")
      ) {
        searches += 1;
      } else if (
        name.includes("bash") ||
        name.includes("shell") ||
        name.includes("command") ||
        name.includes("exec")
      ) {
        commands += 1;
      } else if (
        name.includes("edit") ||
        name.includes("write") ||
        name.includes("patch") ||
        name.includes("replace")
      ) {
        edits += 1;
      } else {
        other += 1;
      }
    }
  }

  const pieces: string[] = [];
  if (threads) pieces.push(`${threads} ${threads === 1 ? "thread" : "threads"}`);
  if (reads) pieces.push(`${reads} ${reads === 1 ? "file" : "files"}`);
  if (searches) pieces.push(`${searches} ${searches === 1 ? "search" : "searches"}`);
  if (commands) pieces.push(`${commands} ${commands === 1 ? "command" : "commands"}`);
  if (edits) pieces.push(`${edits} ${edits === 1 ? "edit" : "edits"}`);
  if (other) pieces.push(`${other} ${other === 1 ? "tool" : "tools"}`);

  if (pieces.length) {
    const verb = edits ? "Updated" : reads || searches || threads ? "Explored" : "Ran";
    return `${verb} ${pieces.join(", ")}`;
  }
  if (thoughts) {
    return thoughts === 1 ? "Thought" : `Thought (${thoughts} steps)`;
  }
  return `${rows.length} steps`;
}

function TurnUsage({ parts }: { parts: AgentDataPart[] }) {
  const ctxPart = parts.find((p) => p.name === "context");
  const usagePart = parts.find((p) => p.name === "usage");
  const ctx = (ctxPart?.data ?? null) as
    | { current_tokens?: number; context_window?: number }
    | null;
  const usage = (usagePart?.data ?? null) as { total_tokens?: number } | null;

  const hasCtx =
    typeof ctx?.current_tokens === "number" &&
    typeof ctx?.context_window === "number" &&
    ctx.context_window > 0;
  const hasUsage = typeof usage?.total_tokens === "number";

  if (!hasCtx && !hasUsage) return null;

  const fraction = hasCtx
    ? Math.min(1, Math.max(0, ctx!.current_tokens! / ctx!.context_window!))
    : 0;
  const pct = Math.round(fraction * 100);
  const r = 5.5;
  const c = 2 * Math.PI * r;

  return (
    <div className="turn-usage" aria-label="Context and token usage">
      {hasCtx && (
        <span
          className="turn-usage-item"
          title={`Context: ${ctx!.current_tokens!.toLocaleString()} / ${ctx!.context_window!.toLocaleString()} (${pct}%)`}
        >
          <svg className="turn-usage-ring" viewBox="0 0 14 14" aria-hidden="true">
            <circle cx="7" cy="7" r={r} className="turn-usage-ring-track" />
            <circle
              cx="7"
              cy="7"
              r={r}
              className="turn-usage-ring-fill"
              strokeDasharray={c}
              strokeDashoffset={c * (1 - fraction)}
            />
          </svg>
          <span>
            {ctx!.current_tokens!.toLocaleString()} /{" "}
            {ctx!.context_window!.toLocaleString()} ({pct}%)
          </span>
        </span>
      )}
      {hasUsage && (
        <span
          className="turn-usage-item"
          title={`Total tokens: ${usage!.total_tokens!.toLocaleString()}`}
        >
          <Zap size={12} aria-hidden="true" />
          <span>total {usage!.total_tokens!.toLocaleString()}</span>
        </span>
      )}
    </div>
  );
}

const USER_BUBBLE_COLLAPSE_PX = 220;

function UserBubble({ row }: { row: Row }) {
  const bubbleRef = useRef<HTMLDivElement>(null);
  const contentRef = useRef<HTMLDivElement>(null);
  const [multiline, setMultiline] = useState(false);
  const [overflows, setOverflows] = useState(false);
  const [expanded, setExpanded] = useState(false);

  useLayoutEffect(() => {
    const el = bubbleRef.current;
    const content = contentRef.current;
    if (!el || !content) return;
    const measure = () => {
      const hasBlockChild = !!content.querySelector(
        "pre, ul, ol, blockquote, img, table, h1, h2, h3, h4",
      );
      const style = window.getComputedStyle(el);
      const padY =
        (parseFloat(style.paddingTop) || 0) +
        (parseFloat(style.paddingBottom) || 0);
      const contentH = content.scrollHeight;
      const boxH = el.getBoundingClientRect().height - padY;
      const lineH =
        parseFloat(style.lineHeight) ||
        (parseFloat(style.fontSize) || 14) * 1.55;

      if (hasBlockChild) {
        setMultiline(true);
      } else if (boxH > 0) {
        setMultiline(boxH > lineH * 1.6);
      } else {
        const text = row.parts
          .filter((p) => p.type === "text" && typeof p.text === "string")
          .map((p) => (p as { text: string }).text)
          .join("\n");
        setMultiline(text.includes("\n"));
      }
      setOverflows(contentH > USER_BUBBLE_COLLAPSE_PX);
    };
    measure();
    if (typeof ResizeObserver === "undefined") return;
    const ro = new ResizeObserver(measure);
    ro.observe(el);
    return () => ro.disconnect();
  }, [row.parts]);

  const clamped = overflows && !expanded;

  return (
    <div
      ref={bubbleRef}
      className="chat-message-bubble"
      data-multiline={multiline ? "true" : "false"}
      data-clamped={clamped ? "true" : undefined}
    >
      <div ref={contentRef} className="user-bubble-content">
        <MessageContent parts={row.parts} isUser />
      </div>
      {overflows && (
        <button
          type="button"
          className="user-bubble-toggle"
          onClick={() => setExpanded((v) => !v)}
        >
          <span>{expanded ? "Show less" : "Show more"}</span>
          {expanded ? <ChevronUp size={13} /> : <ChevronDown size={13} />}
        </button>
      )}
    </div>
  );
}

const MessageRow = memo(function MessageRow({
  row,
  showUsage,
}: {
  row: Row;
  showUsage: boolean;
}) {
  const [copied, setCopied] = useState(false);

  if (row.recap)
    return (
      <section className="turn-recap" aria-label={row.recap.label}>
        <div className="turn-recap-heading">{row.recap.label}</div>
        <div className="turn-recap-content">{row.recap.summary}</div>
      </section>
    );

  if (row.role === "user")
    return (
      <div className="chat-message chat-message-user" data-turn-id={row.id}>
        <div className="chat-message-user-inner">
          <UserBubble row={row} />
        </div>
      </div>
    );

  const plainText = assistantPlainText(row);
  const dataParts = showUsage ? row.parts.filter(isDataPart) : [];
  const hasUsageData = dataParts.some(
    (p) => p.name === "context" || p.name === "usage",
  );
  const copyReply = () => {
    if (!plainText) return;
    void navigator.clipboard?.writeText(plainText);
    setCopied(true);
    window.setTimeout(() => setCopied(false), 1500);
  };

  return (
    <div
      className="chat-message chat-message-assistant"
      data-turn-id={row.id}
      data-tool-only={!plainText || undefined}
    >
      <div className="chat-message-assistant-inner">
        <MessageContent parts={row.parts} />
        {(hasUsageData || plainText) && (
          <div className="message-footer-bar">
            {hasUsageData && <TurnUsage parts={dataParts} />}
            {plainText && (
              <button
                type="button"
                className="message-copy-btn"
                aria-label={copied ? "Copied reply" : "Copy reply"}
                title={copied ? "Copied" : "Copy reply"}
                onClick={copyReply}
              >
                {copied ? <Check size={13} /> : <Copy size={13} />}
              </button>
            )}
          </div>
        )}
      </div>
    </div>
  );
});

const WorkGroup = memo(function WorkGroup({
  rows,
  showUsage,
  live,
}: {
  rows: Row[];
  showUsage: boolean;
  live: boolean;
}) {
  const [open, setOpen] = useState(live);
  const prevLive = useRef(live);

  useLayoutEffect(() => {
    if (prevLive.current && !live) {
      setOpen(false);
    } else if (!prevLive.current && live) {
      setOpen(true);
    }
    prevLive.current = live;
  }, [live]);

  const summary = summarizeWorkRows(rows);

  return (
    <div className="work-group" data-open={open ? "true" : "false"}>
      <button
        type="button"
        className="work-group-toggle"
        aria-expanded={open}
        onClick={() => setOpen((v) => !v)}
      >
        <span>{summary}</span>
        {open ? <ChevronUp size={13} /> : <ChevronDown size={13} />}
      </button>
      {open && (
        <div className="work-group-body">
          {rows.map((row) => (
            <MessageRow key={row.id} row={row} showUsage={showUsage} />
          ))}
        </div>
      )}
    </div>
  );
});

type RenderSegment =
  | { kind: "row"; row: Row }
  | { kind: "work"; id: string; rows: Row[]; isLast: boolean };

function segmentRows(rows: Row[]): RenderSegment[] {
  const out: RenderSegment[] = [];
  let i = 0;
  while (i < rows.length) {
    if (isToolOnlyRow(rows[i])) {
      const start = i;
      while (i < rows.length && isToolOnlyRow(rows[i])) i += 1;
      const chunk = rows.slice(start, i);
      if (chunk.length >= 2) {
        out.push({
          kind: "work",
          id: `work-${chunk[0].id}`,
          rows: chunk,
          isLast: i === rows.length,
        });
      } else {
        out.push({ kind: "row", row: chunk[0] });
      }
    } else {
      out.push({ kind: "row", row: rows[i] });
      i += 1;
    }
  }
  return out;
}

export const MessageList = memo(function MessageList({
  rows,
  showUsage,
  busy = false,
  workspace,
  changedFiles,
  onOpenWorkspace,
  onOpenPalette,
}: {
  rows: Row[];
  showUsage: boolean;
  busy?: boolean;
  workspace?: Workspace | null;
  changedFiles?: number;
  onOpenWorkspace?: () => void;
  onOpenPalette?: () => void;
}) {
  const anchorRef = useRef<HTMLSpanElement>(null);
  const seenDetails = useRef(new WeakSet<HTMLDetailsElement>());
  const wasBusy = useRef(busy);

  useLayoutEffect(() => {
    const root = anchorRef.current?.parentElement;
    if (!root) {
      wasBusy.current = busy;
      return;
    }
    const justFinished = wasBusy.current && !busy;
    wasBusy.current = busy;
    if (busy) return;
    root.querySelectorAll("details").forEach((el) => {
      if (justFinished || !seenDetails.current.has(el)) {
        seenDetails.current.add(el);
        if (el.open) el.open = false;
      }
    });
  }, [rows, busy]);

  const segments = segmentRows(rows);

  return (
    <>
      <span ref={anchorRef} style={{ display: "none" }} aria-hidden="true" />
      {!rows.length && (
        <Welcome
          workspace={workspace}
          changedFiles={changedFiles}
          onOpenWorkspace={onOpenWorkspace}
          onOpenPalette={onOpenPalette}
        />
      )}
      {segments.map((seg) =>
        seg.kind === "work" ? (
          <WorkGroup
            key={seg.id}
            rows={seg.rows}
            showUsage={showUsage}
            live={busy && seg.isLast}
          />
        ) : (
          <MessageRow key={seg.row.id} row={seg.row} showUsage={showUsage} />
        ),
      )}
    </>
  );
});
