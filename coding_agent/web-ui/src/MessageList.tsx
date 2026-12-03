import { memo } from "react";
import { MessageContent, MessageUsage } from "@sarchauhan/chat";
import { isDataPart } from "@sarchauhan/protocol";
import { type Row } from "./events";
import { Welcome } from "./Welcome";

// Memoized: reduce() keeps unchanged rows by identity, so a streamed token
// re-renders only the row it lands in.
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
