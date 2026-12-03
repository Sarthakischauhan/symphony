import {
  memo,
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { createRoot } from "react-dom/client";
import {
  ChatComposer,
  ChatContextProvider,
  LoadingState,
  MessageContent,
  MessageUsage,
  ProviderLogo,
  QuestionWidget,
  ThemeProvider,
  useModel,
  useTheme,
  type ChatAdapter,
} from "@sarchauhan/chat";
import "@sarchauhan/chat/styles.css";
import "./style.css";
import { api, withToken } from "./api";
import { followSession, type RunAccepted } from "./controlPlane";
import { ApprovalCard } from "./Approval";
import { historical, initial, reduce, type Row, type State } from "./events";
import {
  parseFrame,
  type Frame,
  type SessionHistory,
  type SessionSummary,
  type Workspace,
} from "./frames";
import { isDataPart, isToolPart } from "@sarchauhan/protocol";
import { SessionSidebar, stored, type Session } from "./Sidebar";
import type { Preferences } from "./Settings";
import { Welcome } from "./Welcome";
import { ContextMeter } from "./ContextMeter";
import { ThreadPalette } from "./Palette";
import { CircleAlert, Folder, GitBranch, Layers } from "lucide-react";
import { ArtifactsPanel } from "./artifacts/Panel";
import { Button } from "@/components/ui/button";
import {
  SidebarInset,
  SidebarProvider,
  SidebarTrigger,
} from "@/components/ui/sidebar";
import { TooltipProvider } from "@/components/ui/tooltip";

// A held session's history comes with the stream cursor to follow from and
// the run in progress, if any.
type SessionView = SessionHistory & {
  owned: boolean;
  model: string;
  cursor: number;
  hold: string;
  running: string;
};
type CatalogModel = {
  id: string;
  label: string;
  thinkingLevels?: string[];
};
// core_server's GET /api/models.
type Catalog = {
  defaultProviderId: string;
  providers: {
    id: string;
    label: string;
    defaultModel: string;
    models: CatalogModel[];
  }[];
};
// The SDK keys some rules on data-theme, so it carries the OS theme the
// tokens follow.
function ChatRoot({ children }: { children: ReactNode }) {
  const { resolvedTheme } = useTheme();
  return (
    <div className="chat-root workspace" data-theme={resolvedTheme}>
      {children}
    </div>
  );
}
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
const MessageList = memo(function MessageList({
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
// The catalog provider whose model rows include `model` (the row's
// provider is the API route, not the id's prefix).
const providerOf = (catalog: Catalog | null, model: string) =>
  catalog?.providers.find((p) => p.models.some((m) => m.id === model));
// Show the session's own model in the SDK picker once the registry loads.
function ModelSync({
  model,
  catalog,
}: {
  model: string;
  catalog: Catalog | null;
}) {
  const { registry, setProvider } = useModel();
  useEffect(() => {
    const provider = providerOf(catalog, model);
    if (provider) setProvider(provider.id, model);
  }, [model, catalog, registry]);
  return null;
}
// The model new sessions start with: the default provider's default model.
const defaultOf = (catalog: Catalog | null) =>
  catalog?.providers.find((p) => p.id === catalog.defaultProviderId)
    ?.defaultModel;
// The header's model: its provider and catalog label; an unlisted model shows its id.
function modelParts(catalog: Catalog | null, model: string) {
  const provider = providerOf(catalog, model);
  const row = provider?.models.find((m) => m.id === model);
  return { provider: provider?.id ?? "", name: row ? row.label : model };
}
// The server stages PNG, JPEG, GIF and WebP images for the agent; the
// composer filters picked, pasted and dropped files to these.
const IMAGE_TYPES = "image/png,image/jpeg,image/gif,image/webp";
// A composer file part as a run's image attachment (a data URL).
type Attachment = { filename: string; media_type: string; data_url: string };
const knows = (catalog: Catalog | null, model?: string) =>
  !!model &&
  !!catalog?.providers.some((p) => p.models.some((m) => m.id === model));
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
  const [sessions, setSessions] = useState<Session[]>([]),
    [selected, setSelected] = useState(
      sessionStorage.getItem("symphony-session") || "",
    );
  const [state, setState] = useState<State>(initial),
    [owned, setOwned] = useState(false),
    [connected, setConnected] = useState(false);
  const [workspace, setWorkspace] = useState<Workspace | null>(null),
    [catalog, setCatalog] = useState<Catalog | null>(null);
  // Artifact events bump the revision; the panel refetches its listing.
  const [artifactsOpen, setArtifactsOpen] = useState(false),
    [artifactRevision, setArtifactRevision] = useState(0);
  const [sidebarOpen, setSidebarOpen] = useState(
    () => localStorage.getItem("symphony-sidebar-open") !== "false",
  );
  const [preferences, setPreferences] = useState<Preferences>(() => ({
    showUsage: true,
    ...stored("symphony-preferences", {}),
  }));
  // The session event stream being read, and its close.
  const stream = useRef<(() => void) | null>(null),
    generation = useRef(0),
    // Runs started and not yet ended, oldest first: the first is the one a
    // stop or an answer goes to.
    active = useRef<string[]>([]),
    // Each started run's settle, called when its `done` arrives.
    waiters = useRef(new Map<string, () => void>()),
    // Runs whose `done` arrived before their start returned.
    ended = useRef(new Set<string>()),
    // Frames applied since the session opened; the reducer's row ids.
    applied = useRef(0),
    scroller = useRef<HTMLDivElement>(null),
    // Follow new output only while the reader is at the bottom.
    following = useRef(true),
    backlog = useRef<{ frame: Frame; seq: number }[]>([]);
  const latest = useRef({ selected, owned, sessions });
  latest.current = { selected, owned, sessions };
  const error = (e: unknown) =>
    setState((s) => ({
      ...s,
      error: e instanceof Error ? e.message : String(e),
    }));
  // Frames that arrive between paints apply together in one render.
  const enqueue = (frame: Frame, seq: number) => {
    if (backlog.current.push({ frame, seq }) > 1) return;
    const flush = () => {
      const frames = backlog.current;
      backlog.current = [];
      setState((s) =>
        frames.reduce((acc, item) => reduce(acc, item.frame, item.seq), s),
      );
    };
    // Hidden tabs get no animation frames; keep the title badge current.
    if (document.hidden) setTimeout(flush, 100);
    else requestAnimationFrame(flush);
  };
  const [forking, setForking] = useState(false);
  async function fork(id: string) {
    const current = generation.current;
    setForking(true);
    try {
      const event = await api<{
        event: string;
        payload: { session_id: string };
      }>(`sessions/${id}/fork`, {});
      if (event.event !== "session_created" || !event.payload?.session_id)
        throw new Error("Agent did not confirm the fork");
      if (current === generation.current) await open(event.payload.session_id);
      await refresh();
    } catch (e) {
      if (current === generation.current) error(e);
    } finally {
      setForking(false);
    }
  }
  const refresh = () =>
    api<(SessionSummary & { owned: boolean })[]>("sessions")
      .then(setSessions)
      .catch(error);
  const apply = (frame: Frame) => {
    enqueue(frame, ++applied.current);
    if (frame.type === "event" && frame.event.startsWith("artifact_")) {
      setArtifactRevision((n) => n + 1);
      if (frame.event === "artifact_created") setArtifactsOpen(true);
    }
    if (frame.type === "event" && frame.event === "run_started") refresh();
  };
  // Let every started run's caller go, as when the page leaves the session.
  const settleAll = () => {
    waiters.current.forEach((settle) => settle());
    waiters.current.clear();
    ended.current.clear();
    active.current = [];
  };
  // A run ended: apply its end, and settle whoever started it.
  const runEnded = (run: string, frames: Frame[]) => {
    frames.forEach(apply);
    refresh();
    active.current = active.current.filter((id) => id !== run);
    const settle = waiters.current.get(run);
    if (settle) {
      waiters.current.delete(run);
      settle();
    } else ended.current.add(run);
  };
  // Settles when the run's `done` arrives on the session stream.
  const untilEnded = (run: string) =>
    new Promise<void>((resolve) => {
      if (ended.current.delete(run)) resolve();
      else waiters.current.set(run, resolve);
    });
  async function open(id: string) {
    const opened = ++generation.current;
    stream.current?.();
    stream.current = null;
    settleAll();
    backlog.current = [];
    applied.current = 0;
    following.current = true;
    setConnected(false);
    setOwned(false);
    setSelected(id);
    sessionStorage.setItem("symphony-session", id);
    if (!id) return setState(initial());
    try {
      const data = await api<SessionView>(`sessions/${id}`);
      if (opened !== generation.current) return;
      setState({ ...historical(data), model: data.model || "" });
      setOwned(data.owned);
      setConnected(data.owned);
      if (!data.owned) return;
      active.current = data.running ? [data.running] : [];
      // A held session's stream carries everything since the history was read.
      const url = withToken(
        `/api/sessions/${id}/events?after=${id}:${data.hold}:${data.cursor}`,
      );
      stream.current = followSession(id, data.cursor, url, {
        live: () => opened === generation.current,
        frame: apply,
        ended: runEnded,
        connected: setConnected,
        // The server no longer holds this cursor: read the session afresh.
        lost: () => void open(id),
      });
    } catch (e) {
      error(e);
    }
  }
  // Start, resume, or continue the selected session with one prompt. The
  // model and effort picked in the composer apply to this run.
  async function prompt(
    text: string,
    model?: string,
    effort?: string,
    attachments: Attachment[] = [],
  ) {
    const { selected: chosen, owned: live, sessions: list } = latest.current;
    if (chosen && !live && list.find((s) => s.session_id === chosen)?.active)
      throw new Error(
        "This session is open in another Symphony process. Close it there to continue here.",
      );
    // Sending a prompt returns the transcript to the newest output.
    following.current = true;
    const choice = model ? { model } : {};
    type Opened = { session_id: string; model: string };
    let id = chosen;
    if (!id) id = (await api<Opened>("sessions", choice)).session_id;
    else if (!live) await api<Opened>(`sessions/${id}/resume`, choice);
    if (id !== chosen || !live) await open(id);
    const request = {
      message: text,
      ...(model ? { model_id: model } : {}),
      ...(effort ? { reasoning_effort: effort } : {}),
    };
    // A run request has no images; a run with images goes to the session's
    // own route, which stages them for the agent.
    const run = attachments.length
      ? await api<RunAccepted>(`sessions/${id}/runs`, {
          ...request,
          attachments,
        })
      : await api<RunAccepted>("runs", { ...request, session_id: id });
    if (model) setState((s) => ({ ...s, model }));
    refresh();
    // Its `done` may already have arrived on the session stream.
    if (!ended.current.has(run.run_id)) active.current.push(run.run_id);
    return { run: run.run_id, ended: untilEnded(run.run_id) };
  }
  const stop = async (run: string) => {
    if (run) await api(`runs/${run}/interrupt`, {}).catch(error);
  };
  const control = useRef({ prompt, error, catalog, stop });
  control.current = { prompt, error, catalog, stop };
  const adapter = useMemo<ChatAdapter>(
    () => ({
      async *sendMessage(input) {
        const { message, signal, model } = input;
        // chat@0.0.1 passes the picked effort; adapter@0.0.1 types omit it.
        const { thinkingLevel } = input as { thinkingLevel?: string };
        const attachments = message.parts.flatMap((part): Attachment[] => {
          if (part.type !== "file" || !("mediaType" in part)) return [];
          const { mediaType, url, filename } = part;
          if (typeof mediaType !== "string") return [];
          if (!mediaType.startsWith("image/") || typeof url !== "string")
            return [];
          return [
            {
              filename:
                typeof filename === "string" && filename ? filename : "image",
              media_type: mediaType,
              data_url: url,
            },
          ];
        });
        const text = message.parts
          .map((part) => (part.type === "text" ? part.text : ""))
          .join("\n")
          .trim();
        let started: { run: string; ended: Promise<void> };
        try {
          // Ignore the SDK's built-in demo registry if the catalog is missing.
          const known = knows(control.current.catalog, model);
          started = await control.current.prompt(
            text,
            known ? model : undefined,
            known ? thinkingLevel : undefined,
            attachments,
          );
        } catch (failure) {
          control.current.error(failure);
          throw failure;
        }
        // The composer's stop button interrupts the Symphony run.
        const stopped = new Promise<void>((resolve) =>
          signal?.addEventListener(
            "abort",
            () => {
              void control.current.stop(started.run);
              resolve();
            },
            { once: true },
          ),
        );
        await Promise.race([started.ended, stopped]);
      },
    }),
    [],
  );
  useEffect(() => {
    refresh();
    api<Workspace>("info").then(setWorkspace).catch(error);
    api<Catalog>("models")
      .then(setCatalog)
      .catch(() => setCatalog(null));
    if (selected) void open(selected);
    return () => {
      ++generation.current;
      stream.current?.();
      settleAll();
    };
  }, []);
  useLayoutEffect(() => {
    const el = scroller.current;
    if (el && following.current) el.scrollTop = el.scrollHeight;
  }, [state, selected]);
  const handlers = useRef({ open, refresh });
  handlers.current = { open, refresh };
  const onCreate = useCallback(() => void handlers.current.open(""), []);
  const onSelect = useCallback(
    (id: string) => void handlers.current.open(id),
    [],
  );
  const onRefresh = useCallback(() => void handlers.current.refresh(), []);
  const onOpenThread = useCallback(
    (id: string) => void handlers.current.open(id),
    [],
  );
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
  const session = sessions.find((s) => s.session_id === selected);
  const locked = !!selected && !owned && !!session?.active;
  const shown = modelParts(catalog, state.model);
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
        <ThreadPalette sessions={sessions} onOpen={onOpenThread} />
        <SidebarInset>
          <ThemeProvider theme="system">
            <ChatRoot>
              <header className="topbar">
                <SidebarTrigger aria-label="Open session navigation" />
                <div className="topbar-title">
                  <span className="topbar-place" title={workspace?.path}>
                    {workspace ? (
                      <>
                        <span>
                          <Folder aria-hidden="true" />
                          {workspace.name}
                        </span>
                        {workspace.branch && (
                          <span>
                            <GitBranch aria-hidden="true" />
                            {workspace.branch}
                          </span>
                        )}
                      </>
                    ) : (
                      "symphony"
                    )}
                  </span>
                  <span className="title" title={selected || undefined}>
                    {session?.first_message ||
                      (selected ? "Untitled session" : "New session")}
                  </span>
                </div>
                {/* A live, connected session shows its context gauge; other
                    states keep a short plain-text status. */}
                {selected && !(owned && connected) && (
                  <span
                    className="status-badge"
                    data-status={owned ? "waiting" : "history"}
                  >
                    {owned ? "reconnecting…" : locked ? "read only" : "history"}
                  </span>
                )}
                <ContextMeter context={state.context} usage={state.usage} />
                {session && (
                  <Button
                    variant="outline"
                    size="sm"
                    disabled={forking}
                    onClick={() => void fork(selected)}
                  >
                    Fork session
                  </Button>
                )}
                {state.model && (
                  <span className="model" title={state.model}>
                    {shown.provider && (
                      <ProviderLogo provider={shown.provider} />
                    )}
                    {shown.name}
                  </span>
                )}
                {selected && (
                  <Button
                    variant="outline"
                    size="sm"
                    aria-pressed={artifactsOpen}
                    onClick={() => setArtifactsOpen(!artifactsOpen)}
                  >
                    <Layers aria-hidden="true" />
                    Artifacts
                  </Button>
                )}
                {owned && state.busy && (
                  <Button
                    variant="outline"
                    size="sm"
                    onClick={() => void stop(active.current[0] ?? "")}
                  >
                    Stop run
                  </Button>
                )}
                {selected && !owned && !locked && (
                  <Button
                    size="sm"
                    onClick={() =>
                      api(`sessions/${selected}/resume`, {})
                        .then(() => open(selected))
                        .then(refresh)
                        .catch(error)
                    }
                  >
                    Resume session
                  </Button>
                )}
              </header>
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
