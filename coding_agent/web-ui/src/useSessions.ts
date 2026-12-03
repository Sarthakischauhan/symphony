import { useEffect, useRef, useState } from "react";
import { api, withToken } from "./api";
import { followSession } from "./controlPlane";
import { historical, initial, reduce, type State } from "./events";
import {
  type Frame,
  type SessionHistory,
  type SessionSummary,
  type Workspace,
} from "./frames";
import type { Session } from "./Sidebar";
import type { Catalog } from "./catalog";

// A held session's history comes with the stream cursor to follow from and
// the run in progress, if any.
type SessionView = SessionHistory & {
  owned: boolean;
  model: string;
  cursor: number;
  hold: string;
  running: string;
};

export function useSessions() {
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
  return {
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
  };
}
