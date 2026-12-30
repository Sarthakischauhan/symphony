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
import { ContextMeter } from "./ContextMeter";
import { DiffModal } from "./DiffModal";
import { type State } from "./events";
import { isToolPart } from "@sarchauhan/protocol";
import { SessionSidebar, stored } from "./Sidebar";
import type { Preferences } from "./Settings";
import { ThreadPalette } from "./Palette";
import { CircleAlert, Folder, GitBranch } from "lucide-react";
import { SidebarInset, SidebarProvider } from "@/components/ui/sidebar";
import { TooltipProvider } from "@/components/ui/tooltip";
import { ModelSync, defaultOf, preloadCatalogLogos } from "./catalog";
import { ChatRoot, MessageList } from "./MessageList";
import { RightRail, type RailSection } from "./RightRail";
import { ThreadMentions } from "./ThreadMentions";
import { Topbar } from "./Topbar";
import { TurnScrubber } from "./TurnScrubber";
import { useSessions } from "./useSessions";
import { useChatAdapter } from "./useChatAdapter";
import { useWorkspaceData } from "./useWorkspaceData";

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
  const [railOpen, setRailOpen] = useState(
    () => localStorage.getItem("symphony-rail-open") === "true",
  );
  const [railSection, setRailSection] = useState<RailSection>(null);
  const [diffModalOpen, setDiffModalOpen] = useState(false);
  const [selectedDiffPath, setSelectedDiffPath] = useState<string>("");
  const [composerMultiline, setComposerMultiline] = useState(false);
  const composerWrapRef = useRef<HTMLDivElement>(null);
  const [preferences, setPreferences] = useState<Preferences>(() => ({
    showUsage: true,
    theme: "system",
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
  const { changes, files, refreshWorkspace } = useWorkspaceData(
    `${selected}:${state.busy ? "1" : "0"}:${artifactRevision}`,
  );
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
  const onRefresh = useCallback(() => {
    void handlers.current.refresh();
    refreshWorkspace();
  }, [refreshWorkspace]);
  const onFork = useCallback(
    () => void handlers.current.fork(handlers.current.selected),
    [],
  );
  const onStop = useCallback(
    () => void handlers.current.stop(active.current[0] ?? ""),
    [],
  );
  const onToggleArtifacts = useCallback(() => {
    setArtifactsOpen((wasOpen) => {
      const next = !wasOpen;
      if (next) {
        setRailOpen(true);
        setRailSection("artifacts");
      } else {
        setRailSection(null);
      }
      return next;
    });
  }, [setArtifactsOpen]);
  const onToggleRail = useCallback(() => {
    setRailOpen((open) => {
      const next = !open;
      localStorage.setItem("symphony-rail-open", String(next));
      if (!next) setArtifactsOpen(false);
      return next;
    });
  }, [setArtifactsOpen]);
  const openDiffModal = useCallback((path?: string) => {
    if (path) setSelectedDiffPath(path);
    setDiffModalOpen(true);
  }, []);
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
  const isEmpty = state.rows.length === 0 && !pending.length;
  const hasChanges = (changes?.files.length ?? 0) > 0;
  const onExport = useCallback(() => {
    const lines: string[] = [`# ${title}`, ""];
    for (const row of state.rows) {
      lines.push(row.role === "user" ? "## User" : "## Assistant", "");
      for (const part of row.parts) {
        if (part.type === "text" && typeof part.text === "string") {
          lines.push(part.text, "");
        } else if (isToolPart(part)) {
          lines.push(`- Tool: \`${part.toolName}\` (${part.state})`, "");
        }
      }
    }
    const blob = new Blob([lines.join("\n")], { type: "text/markdown;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `${title.toLowerCase().replace(/[^a-z0-9]+/g, "-").slice(0, 40) || "symphony-session"}.md`;
    a.click();
    URL.revokeObjectURL(url);
  }, [state.rows, title]);
  const onJumpTurn = useCallback((rowId: string) => {
    const el = scroller.current?.querySelector(`[data-turn-id="${rowId}"]`);
    el?.scrollIntoView({ behavior: "smooth", block: "start" });
  }, [scroller]);
  useEffect(() => {
    preloadCatalogLogos(catalog);
  }, [catalog]);
  useEffect(() => {
    const wrap = composerWrapRef.current;
    if (!wrap) return;
    const sync = () => {
      const ta = wrap.querySelector("textarea");
      const hasAttach = !!wrap.querySelector(".chat-attachments");
      if (!ta) {
        setComposerMultiline(hasAttach);
        return;
      }
      const text = ta.value;
      if (hasAttach) {
        setComposerMultiline(true);
        return;
      }
      if (!text.length) {
        setComposerMultiline(false);
        return;
      }
      if (text.includes("\n")) {
        setComposerMultiline(true);
        return;
      }
      setComposerMultiline((prev) => {
        if (prev) {
          return text.length >= 40 || ta.scrollHeight > 44;
        }
        return ta.scrollHeight > 52;
      });
    };
    const scheduleSync = () => window.requestAnimationFrame(sync);
    const observer = new MutationObserver(sync);
    observer.observe(wrap, { childList: true, subtree: true });
    wrap.addEventListener("input", scheduleSync, true);
    wrap.addEventListener("keydown", scheduleSync, true);
    wrap.addEventListener("click", scheduleSync, true);
    return () => {
      observer.disconnect();
      wrap.removeEventListener("input", scheduleSync, true);
      wrap.removeEventListener("keydown", scheduleSync, true);
      wrap.removeEventListener("click", scheduleSync, true);
    };
  }, [selected]);
  useEffect(() => {
    const theme = preferences.theme ?? "system";
    if (theme === "system") delete document.documentElement.dataset.theme;
    else document.documentElement.dataset.theme = theme;
  }, [preferences.theme]);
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
          activeModel={state.model}
          context={state.context}
          usage={state.usage}
          messageCount={state.rows.length}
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
          <ThemeProvider
            theme={preferences.theme === "warm" ? "light" : (preferences.theme ?? "system")}
          >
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
                railOpen={railOpen}
                onFork={onFork}
                onStop={onStop}
                onToggleArtifacts={onToggleArtifacts}
                onToggleRail={onToggleRail}
                onExport={!isEmpty ? onExport : undefined}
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
              <div className="workspace-body" data-empty={isEmpty || undefined}>
                <div className="workspace-main">
                  <TurnScrubber rows={state.rows} onJump={onJumpTurn} />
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
                        busy={state.busy}
                        workspace={workspace}
                        changedFiles={changes?.files.length ?? 0}
                        onOpenWorkspace={() => openDiffModal()}
                        onOpenPalette={() =>
                          window.dispatchEvent(
                            new KeyboardEvent("keydown", { key: "k", metaKey: true }),
                          )
                        }
                      />
                      {pending.map((q) => {
                        const answer = async (value: string) => {
                          await api(`runs/${active.current[0] ?? ""}/answer`, {
                            request_id: q.request_id,
                            value,
                          });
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
                      {Object.entries(state.widgets ?? {}).map(([plugin, widget]) => (
                        <section key={plugin} aria-label={widget.title}>
                          {widget.jpeg && (
                            <details>
                              <summary>{widget.title} preview</summary>
                              <img width="100%" alt={widget.title + " preview"} src={`data:image/jpeg;base64,${widget.jpeg}`} />
                            </details>
                          )}
                          <div className="run-status" role={widget.warning ? "alert" : "status"} style={{ flexWrap: "wrap" }}>
                            <strong>{widget.title}</strong>
                            <span>{widget.busy && !state.busy ? "Interrupted" : widget.message}</span>
                            <span className="run-status-target">{widget.detail}</span>
                          </div>
                        </section>
                      ))}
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
                  <div
                    className="chat-composer"
                    ref={composerWrapRef}
                    data-multiline={composerMultiline ? "true" : "false"}
                  >
                    {locked && (
                      <p className="composer-note">
                        Open in another Symphony process. Close it there to continue
                        here.
                      </p>
                    )}
                    {hasChanges && changes && (
                      <div className="composer-changes-bar">
                        <button
                          type="button"
                          className="composer-changes-pill"
                          onClick={() => openDiffModal()}
                        >
                          <span>Changes</span>
                          {changes.total_added > 0 && (
                            <span className="stat-add">+{changes.total_added}</span>
                          )}
                          {changes.total_removed > 0 && (
                            <span className="stat-del">−{changes.total_removed}</span>
                          )}
                        </button>
                      </div>
                    )}
                    <ChatContextProvider
                      adapter={adapter}
                      defaultThreadId={selected || "new"}
                      defaultProvider=""
                      registryUrl={withToken("/api/models")}
                    >
                      <ModelSync model={state.model} catalog={catalog} />
                      <ThreadMentions
                        sessions={sessions}
                        selected={selected}
                        onOpen={refresh}
                      >
                        <ChatComposer
                          showModelSelector={!!catalog}
                          collapsedVariant="circle"
                          attachmentAccept={IMAGE_TYPES}
                          inputLabel="Coding task"
                          placeholder={
                            selected
                              ? "Send follow-up…"
                              : "Ask Symphony to build, fix bugs, explore…"
                          }
                        />
                      </ThreadMentions>
                    </ChatContextProvider>
                    {(workspace || state.context?.limit) && (
                      <div className="composer-status-line">
                        <span className="composer-status-left">
                          {workspace?.branch && (
                            <span className="composer-status-item">
                              <GitBranch size={12} aria-hidden="true" />
                              {workspace.branch}
                            </span>
                          )}
                          {workspace?.name && (
                            <span className="composer-status-item">
                              <Folder size={12} aria-hidden="true" />
                              {workspace.name}
                            </span>
                          )}
                        </span>
                        <span className="composer-status-right">
                          <ContextMeter
                            context={state.context}
                            usage={state.usage}
                            sessionId={selected}
                          />
                        </span>
                      </div>
                    )}
                  </div>
                </div>
                <RightRail
                  open={railOpen || (!!selected && artifactsOpen)}
                  section={artifactsOpen && !railSection ? "artifacts" : railSection}
                  workspace={workspace}
                  model={state.model}
                  selectedSession={selected}
                  artifactRevision={artifactRevision}
                  rows={state.rows}
                  changes={changes}
                  files={files}
                  onSelectSection={(next) => {
                    setRailSection(next);
                    setArtifactsOpen(next === "artifacts");
                  }}
                  onOpenDiffModal={openDiffModal}
                  onClose={() => {
                    setRailOpen(false);
                    setRailSection(null);
                    setArtifactsOpen(false);
                    localStorage.setItem("symphony-rail-open", "false");
                  }}
                  onRefreshWorkspace={refreshWorkspace}
                />
              </div>
              <DiffModal
                open={diffModalOpen}
                files={changes?.files ?? []}
                initialPath={selectedDiffPath}
                branch={changes?.branch || workspace?.branch}
                onClose={() => setDiffModalOpen(false)}
              />
            </ChatRoot>
          </ThemeProvider>
        </SidebarInset>
      </SidebarProvider>
    </TooltipProvider>
  );
}
const root = document.getElementById("root");
if (root) createRoot(root).render(<App />);
