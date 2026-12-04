import { memo, type ReactNode } from "react";
import { MessageContent, MessageUsage, useTheme } from "@sarchauhan/chat";
import { isDataPart } from "@sarchauhan/protocol";
import { type Row } from "./events";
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
const MessageRow = memo(function MessageRow({
  row,
  showUsage,
}: {
  row: Row;
  showUsage: boolean;
}) {
  if (row.role === "user")
    return (
      <div className="chat-message chat-message-user">
        <div className="chat-message-user-inner">
          <div className="chat-message-bubble">
            <MessageContent parts={row.parts} isUser />
          </div>
        </div>
      </div>
    );
  return (
    <div className="chat-message chat-message-assistant">
      <div className="chat-message-assistant-inner">
        <MessageContent parts={row.parts} />
        {showUsage && <MessageUsage parts={row.parts.filter(isDataPart)} />}
      </div>
    </div>
  );
});

export const MessageList = memo(function MessageList({
  rows,
  showUsage,
}: {
  rows: Row[];
  showUsage: boolean;
}) {
  return (
    <>
      {!rows.length && <Welcome />}
      {rows.map((row) => (
        <MessageRow key={row.id} row={row} showUsage={showUsage} />
      ))}
    </>
  );
});
