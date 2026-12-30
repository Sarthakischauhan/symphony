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
  const [artifactsOpen, setArtifactsOpen] = useState(false),
    [artifactRevision, setArtifactRevision] = useState(0);
  const stream = useRef<(() => void) | null>(null),
    generation = useRef(0),
    active = useRef<string[]>([]),
    waiters = useRef(new Map<string, () => void>()),
    ended = useRef(new Set<string>()),
    applied = useRef(0),
    scroller = useRef<HTMLDivElement>(null),
    following = useRef(true),
    backlog = useRef<{ frame: Frame; seq: number }[]>([]);
  const latest = useRef({ selected, owned, sessions });
  latest.current = { selected, owned, sessions };
  const error = (e: unknown) =>
    setState((s) => ({
      ...s,
      error: e instanceof Error ? e.message : String(e),
    }));
  const enqueue = (frame: Frame, seq: number) => {
    if (backlog.current.push({ frame, seq }) > 1) return;
    const flush = () => {
      const frames = backlog.current;
      backlog.current = [];
      setState((s) =>
        frames.reduce((acc, item) => reduce(acc, item.frame, item.seq), s),
      );
    };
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
  const settleAll = () => {
    waiters.current.forEach((settle) => settle());
    waiters.current.clear();
    ended.current.clear();
    active.current = [];
  };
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
      const url = withToken(
        `/api/sessions/${id}/events?after=${id}:${data.hold}:${data.cursor}`,
      );
      stream.current = followSession(id, data.cursor, url, {
        live: () => opened === generation.current,
        frame: apply,
        ended: runEnded,
        connected: setConnected,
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
