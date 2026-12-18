import { useMemo } from "react";
import { isToolPart } from "@sarchauhan/protocol";
import type { Row } from "./events";

type TurnEntry = {
  id: string;
  index: number;
  preview: string;
  tools: number;
};

function rowText(row: Row): string {
  for (const part of row.parts) {
    if (part.type === "text" && typeof part.text === "string" && part.text.trim()) {
      return part.text.trim().replace(/\s+/g, " ");
    }
  }
  return "Prompt";
}

export function TurnScrubber({
  rows,
  onJump,
}: {
  rows: Row[];
  onJump: (rowId: string) => void;
}) {
  const turns = useMemo<TurnEntry[]>(() => {
    const out: TurnEntry[] = [];
    for (let i = 0; i < rows.length; i++) {
      const row = rows[i];
      if (row.role !== "user") continue;
      const next = rows[i + 1];
      const tools =
        next?.role === "assistant"
          ? next.parts.filter(isToolPart).length
          : 0;
      out.push({
        id: row.id,
        index: out.length + 1,
        preview: rowText(row).slice(0, 72),
        tools,
      });
    }
    return out;
  }, [rows]);

  if (turns.length < 2) return null;

  return (
    <nav className="turn-scrubber" aria-label="Conversation turns">
      <div className="turn-scrubber-ticks" aria-hidden="true">
        {turns.map((turn) => (
          <span
            key={turn.id}
            className="turn-scrubber-tick"
            data-has-tools={turn.tools > 0 || undefined}
          />
        ))}
      </div>
      <div className="turn-scrubber-popover">
        <div className="turn-scrubber-head">
          <span>Turns</span>
          <span>{turns.length}</span>
        </div>
        <ol className="turn-scrubber-list">
          {turns.map((turn) => (
            <li key={turn.id}>
              <button
                type="button"
                className="turn-scrubber-item"
                onClick={() => onJump(turn.id)}
              >
                <span className="turn-scrubber-num">{turn.index}</span>
                <span className="turn-scrubber-text">{turn.preview}</span>
                {turn.tools > 0 && (
                  <span className="turn-scrubber-tools">{turn.tools}</span>
                )}
              </button>
            </li>
          ))}
        </ol>
      </div>
    </nav>
  );
}
