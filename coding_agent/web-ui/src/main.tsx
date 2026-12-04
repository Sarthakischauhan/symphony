import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
} from "react";
import { createRoot } from "react-dom/client";
import {
  ChatComposer,
  ChatContextProvider,
  LoadingState,
  QuestionWidget,
  ThemeProvider,
} from "@sarchauhan/chat";
import "@sarchauhan/chat/styles.css";
import "./style.css";
import { api, withToken } from "./api";
import { ApprovalCard } from "./Approval";
import { type State } from "./events";
import { isToolPart } from "@sarchauhan/protocol";
import { SessionSidebar, stored } from "./Sidebar";
import type { Preferences } from "./Settings";
import { ThreadPalette } from "./Palette";
import { CircleAlert } from "lucide-react";
import { ArtifactsPanel } from "./artifacts/Panel";
import { SidebarInset, SidebarProvider } from "@/components/ui/sidebar";
import { TooltipProvider } from "@/components/ui/tooltip";
import { ModelSync, defaultOf } from "./catalog";
import { ChatRoot, MessageList } from "./MessageList";
import { Topbar } from "./Topbar";
import { useSessions } from "./useSessions";
import { useChatAdapter } from "./useChatAdapter";

// The server stages PNG, JPEG, GIF and WebP images for the agent; the
// composer filters picked, pasted and dropped files to these.
const IMAGE_TYPES = "image/png,image/jpeg,image/gif,image/webp";
const activity = (state: State) => {
  const tool = state.rows
    .at(-1)
    ?.parts.filter(isToolPart)
    .findLast((part) => part.state === "input-available");
  return tool
    ? { verb: "Running", target: tool.toolName }
    : { verb: "Thinking", target: "" };
};

export function App() {
  const [sidebarOpen, setSidebarOpen] = useState(
    () => localStorage.getItem("symphony-sidebar-open") !== "false",
  );
  const [preferences, setPreferences] = useState<Preferences>(() => ({
    showUsage: true,
    ...stored("symphony-preferences", {}),
  }));
  const session = useSessions();
  const {
    sessions,
    selected,
    state,
    setState,
    owned,
    connected,
    workspace,
    catalog,
    artifactsOpen,
    setArtifactsOpen,
    artifactRevision,
    scroller,
    following,
    active,
    ended,
    latest,
    error,
    refresh,
    open,
    fork,
    forking,
    untilEnded,
  } = session;
  const { adapter, stop } = useChatAdapter({
    catalog,
    open,
    refresh,
    setState,
    error,
    latest,
    ended,
    active,
    following,
    untilEnded,
  });
  useLayoutEffect(() => {
    const el = scroller.current;
    if (el && following.current) el.scrollTop = el.scrollHeight;
  }, [state, selected]);
  const handlers = useRef({ open, refresh, fork, stop, selected, error });
  handlers.current = { open, refresh, fork, stop, selected, error };
  const onCreate = useCallback(() => void handlers.current.open(""), []);
  const onSelect = useCallback(
    (id: string) => void handlers.current.open(id),
    [],
  );
  const onRefresh = useCallback(() => void handlers.current.refresh(), []);
  const onFork = useCallback(
    () => void handlers.current.fork(handlers.current.selected),
    [],
  );
  const onStop = useCallback(
    () => void handlers.current.stop(active.current[0] ?? ""),
    [],
  );
  const onToggleArtifacts = useCallback(
    () => setArtifactsOpen((open) => !open),
    [],
  );
  const onResume = useCallback(() => {
    const { selected, open, refresh, error } = handlers.current;
    api(`sessions/${selected}/resume`, {})
      .then(() => open(selected))
      .then(refresh)
      .catch(error);
  }, []);
  const setSidebarOpenAndStore = useCallback((value: boolean) => {
    setSidebarOpen(value);
    localStorage.setItem("symphony-sidebar-open", String(value));
  }, []);
  const changePreferences = useCallback((value: Preferences) => {
    setPreferences(value);
    localStorage.setItem("symphony-preferences", JSON.stringify(value));
  }, []);
  const pending = Object.values(state.pending);
  const status = activity(state);
  const current = sessions.find((s) => s.session_id === selected);
  const locked = !!selected && !owned && !!current?.active;
  const title =
    current?.first_message || (selected ? "Untitled session" : "New session");
  useEffect(() => {
    document.title = pending.length
      ? "Needs your input · Symphony"
      : state.busy
        ? "Working · Symphony"
        : "Symphony";
  }, [pending.length, state.busy]);
  return (
    <TooltipProvider>
      <SidebarProvider open={sidebarOpen} onOpenChange={setSidebarOpenAndStore}>
        <SessionSidebar
          workspace={workspace}
          defaultModel={defaultOf(catalog)}
          preferences={preferences}
          onPreferencesChange={changePreferences}
          sessions={sessions}
          selected={selected}
          onCreate={onCreate}
          onRefresh={onRefresh}
          onSelect={onSelect}
        />
        <ThreadPalette sessions={sessions} onOpen={onSelect} />
        <SidebarInset>
          <ThemeProvider theme="system">
            <ChatRoot>
              <Topbar
                workspace={workspace}
                selected={selected}
                title={title}
                canFork={!!current}
                model={state.model}
                catalog={catalog}
                owned={owned}
                connected={connected}
                locked={locked}
                busy={state.busy}
                forking={forking}
                artifactsOpen={artifactsOpen}
                context={state.context}
                usage={state.usage}
                onFork={onFork}
                onStop={onStop}
                onToggleArtifacts={onToggleArtifacts}
                onResume={onResume}
              />
              {state.error && (
                <p className="banner" role="alert">
                  <CircleAlert aria-hidden="true" />
                  {state.error}
                  <button
                    aria-label="Dismiss error"
                    onClick={() => setState((s) => ({ ...s, error: "" }))}
                  >
                    ×
                  </button>
                </p>
              )}
              <div
                className="chat-messages"
                ref={scroller}
                aria-live="polite"
                onScroll={(e) => {
                  const el = e.currentTarget;
                  following.current =
                    el.scrollHeight - el.scrollTop - el.clientHeight < 80;
                }}
              >
                <div className="chat-messages-inner">
                  <MessageList
                    rows={state.rows}
                    showUsage={preferences.showUsage}
                  />
                  {pending.map((q) => {
                    // Both widgets answer the run that asked.
                    const answer = async (value: string) => {
                      await api(`runs/${active.current[0] ?? ""}/answer`, {
                        request_id: q.request_id,
                        value,
                      });
                      // The protocol has no answered frame; the next run
                      // event (or done) confirms it.
                      setState((s) => {
                        const pending = { ...s.pending };
                        delete pending[q.request_id];
                        return { ...s, pending };
                      });
                    };
                    return q.kind === "approval" ? (
                      <ApprovalCard
                        key={q.request_id}
                        question={q}
                        onAnswer={answer}
                      />
                    ) : (
                      <QuestionWidget
                        key={q.request_id}
                        prompt={q.question}
                        options={q.choices || []}
                        allowCustom
                        onSubmit={(reply) =>
                          answer(reply.text || reply.values.join(", "))
                        }
                      />
                    );
                  })}
                  {state.busy && !pending.length && (
                    <div className="run-status">
                      <LoadingState label={status.verb} compact />
                      {status.target && (
                        <span className="run-status-target">
                          {status.target}
                        </span>
                      )}
                    </div>
                  )}
                </div>
              </div>
              {selected && artifactsOpen && (
                <ArtifactsPanel
                  sessionId={selected}
                  revision={artifactRevision}
                  onClose={() => setArtifactsOpen(false)}
                />
              )}
              <div className="chat-composer">
                {locked && (
                  <p className="composer-note">
                    Open in another Symphony process. Close it there to continue
                    here.
                  </p>
                )}
                <ChatContextProvider
                  adapter={adapter}
                  defaultThreadId={selected || "new"}
                  defaultProvider=""
                  registryUrl={withToken("/api/models")}
                >
                  <ModelSync model={state.model} catalog={catalog} />
                  {/* The circle variant carries the model picker; style.css
                      keeps the resting composer a full-width bar. */}
                  <ChatComposer
                    showModelSelector={!!catalog}
                    collapsedVariant="circle"
                    attachmentAccept={IMAGE_TYPES}
                    inputLabel="Coding task"
                    placeholder={
                      selected
                        ? "Describe the next change…"
                        : "Describe a coding task…"
                    }
                  />
                </ChatContextProvider>
              </div>
            </ChatRoot>
          </ThemeProvider>
        </SidebarInset>
      </SidebarProvider>
    </TooltipProvider>
  );
}
const root = document.getElementById("root");
if (root) createRoot(root).render(<App />);
