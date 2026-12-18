import { memo, useLayoutEffect, useRef, useState, type ReactNode } from "react";
import { Check, Copy, Zap } from "lucide-react";
import { MessageContent, useTheme } from "@sarchauhan/chat";
import { isDataPart, type AgentDataPart } from "@sarchauhan/protocol";
import { type Row } from "./events";
import type { Workspace } from "./frames";
import { Welcome } from "./Welcome";

// The SDK keys some rules on data-theme, so it carries the OS theme the
// tokens follow.
export function ChatRoot({ children }: { children: ReactNode }) {
  const { resolvedTheme } = useTheme();
  return (
    <div className="chat-root workspace" data-theme={resolvedTheme}>
      {children}
    </div>
  );
}

// reduce() copy-on-write keeps unchanged row objects by identity, so a
// streamed token only changes the row it lands in. MessageRow's memo
// compares that identity. MessageList still re-renders during a stream
// because reduce() allocates a new rows array; its memo only skips when
// App re-renders for other state (approvals, session list) and rows is
// unchanged.
function assistantPlainText(row: Row) {
  return row.parts
    .filter((p) => p.type === "text" && typeof p.text === "string")
    .map((p) => (p as { text: string }).text)
    .join("\n\n")
    .trim();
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
    <div
      className="turn-usage"
      aria-label="Context and token usage"
    >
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
            {ctx!.current_tokens!.toLocaleString()} / {ctx!.context_window!.toLocaleString()} ({pct}%)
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

function UserBubble({ row }: { row: Row }) {
  const bubbleRef = useRef<HTMLDivElement>(null);
  const [multiline, setMultiline] = useState(false);

  useLayoutEffect(() => {
    const el = bubbleRef.current;
    if (!el) return;
    const measure = () => {
      const hasBlockChild = !!el.querySelector(
        "pre, ul, ol, blockquote, img, table",
      );
      if (hasBlockChild) {
        setMultiline(true);
        return;
      }
      const style = window.getComputedStyle(el);
      const padY =
        (parseFloat(style.paddingTop) || 0) +
        (parseFloat(style.paddingBottom) || 0);
      const contentH = el.getBoundingClientRect().height - padY;
      const lineH =
        parseFloat(style.lineHeight) ||
        (parseFloat(style.fontSize) || 14) * 1.55;
      if (contentH > 0) {
        setMultiline(contentH > lineH * 1.6);
      } else {
        const text = row.parts
          .filter((p) => p.type === "text" && typeof p.text === "string")
          .map((p) => (p as { text: string }).text)
          .join("\n");
        setMultiline(text.includes("\n"));
      }
    };
    measure();
    if (typeof ResizeObserver === "undefined") return;
    const ro = new ResizeObserver(measure);
    ro.observe(el);
    return () => ro.disconnect();
  }, [row.parts]);

  return (
    <div
      ref={bubbleRef}
      className="chat-message-bubble"
      data-multiline={multiline ? "true" : "false"}
    >
      <MessageContent parts={row.parts} isUser />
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
      {rows.map((row) => (
        <MessageRow key={row.id} row={row} showUsage={showUsage} />
      ))}
    </>
  );
});
