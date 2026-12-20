import {
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type KeyboardEvent,
  type ReactNode,
  type SyntheticEvent,
} from "react";
import { useComposer } from "@sarchauhan/chat";
import type { Session } from "./Sidebar";

export type Mention = { start: number; end: number; query: string };

export function activeMention(text: string, caret: number): Mention | null {
  const match = /(?<!\S)#([^\s#]*)$/.exec(text.slice(0, caret));
  if (!match) return null;
  const rest = /^[^\s#]*/.exec(text.slice(caret))?.[0] ?? "";
  return { start: match.index, end: caret + rest.length, query: match[1] };
}

export function completeMention(text: string, mention: Mention, handle: string) {
  const before = `${text.slice(0, mention.start)}#${handle} `;
  return { text: before + text.slice(mention.end).replace(/^ /, ""), caret: before.length };
}

export function matchThreads(sessions: Session[], selected: string, query: string) {
  const needle = query.toLowerCase();
  return sessions.filter(
    (session) =>
      session.session_id !== selected &&
      session.message_count > 0 &&
      (session.handle.toLowerCase().includes(needle) ||
        session.first_message.toLowerCase().includes(needle)),
  );
}

export function ThreadMentions({
  sessions,
  selected,
  onOpen,
  children,
}: {
  sessions: Session[];
  selected: string;
  onOpen: () => void;
  children: ReactNode;
}) {
  const { input, setInput } = useComposer();
  const root = useRef<HTMLDivElement>(null),
    list = useRef<HTMLUListElement>(null),
    nextCaret = useRef<number | null>(null);
  const [caret, setCaret] = useState<number | null>(null),
    [dismissed, setDismissed] = useState<number | null>(null),
    [active, setActive] = useState(0);
  const mention = caret === null ? null : activeMention(input, caret);
  const start = mention?.start ?? null;
  const query = mention?.query ?? null;
  const matches = useMemo(
    () => (query === null ? [] : matchThreads(sessions, selected, query)),
    [sessions, selected, query],
  );
  const open = !!mention && start !== dismissed && matches.length > 0;

  useLayoutEffect(() => {
    if (nextCaret.current === null) return;
    const textarea = root.current?.querySelector("textarea");
    textarea?.focus();
    textarea?.setSelectionRange(nextCaret.current, nextCaret.current);
    setCaret(nextCaret.current);
    nextCaret.current = null;
  }, [input]);
  useLayoutEffect(() => {
    if (start === null) setDismissed(null);
    else onOpen();
  }, [start]);
  useLayoutEffect(() => setActive(0), [query]);

  const track = (event: SyntheticEvent) => {
    if (event.target instanceof HTMLTextAreaElement)
      setCaret(event.target.selectionStart);
  };
  const choose = (session: Session) => {
    if (!mention) return;
    const completed = completeMention(input, mention, session.handle);
    nextCaret.current = completed.caret;
    setInput(completed.text);
  };
  const move = (step: number) => {
    const next = (active + step + matches.length) % matches.length;
    setActive(next);
    list.current?.children[next]?.scrollIntoView({ block: "nearest" });
  };
  const onKey = (event: KeyboardEvent) => {
    if (!open || event.nativeEvent.isComposing) return;
    if (!(event.target instanceof HTMLTextAreaElement)) return;
    if (event.key === "ArrowDown") move(1);
    else if (event.key === "ArrowUp") move(-1);
    else if (event.key === "Enter" || event.key === "Tab") {
      if (event.shiftKey) return;
      choose(matches[active] ?? matches[0]);
    } else if (event.key === "Escape") setDismissed(start);
    else return;
    event.preventDefault();
    event.stopPropagation();
  };
  return (
    <div
      className="thread-mentions"
      ref={root}
      onInputCapture={track}
      onSelectCapture={track}
      onKeyDownCapture={onKey}
      onBlurCapture={() => setCaret(null)}
      onFocusCapture={track}
    >
      {open && (
        <div className="thread-menu" onMouseDown={(event) => event.preventDefault()}>
          <p>Link a thread</p>
          <ul role="listbox" aria-label="Link a thread" ref={list}>
            {matches.map((session, index) => (
              <li
                key={session.session_id}
                role="option"
                aria-selected={index === active}
                data-active={index === active || undefined}
                onMouseMove={() => setActive(index)}
                onClick={() => choose(session)}
              >
                <span className="palette-title">
                  {session.first_message || "Untitled session"}
                </span>
                <span className="palette-meta">
                  {`${new Date(session.updated_at).toLocaleDateString(undefined, { month: "short", day: "numeric" })} · ${session.message_count} messages`}
                </span>
              </li>
            ))}
          </ul>
        </div>
      )}
      {children}
    </div>
  );
}
