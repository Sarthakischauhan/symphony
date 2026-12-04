import {
  useMemo,
  useRef,
  type Dispatch,
  type MutableRefObject,
  type SetStateAction,
} from "react";
import { type ChatAdapter } from "@sarchauhan/chat";
import { api } from "./api";
import { type RunAccepted } from "./controlPlane";
import { type State } from "./events";
import type { Session } from "./Sidebar";
import { knows, type Catalog } from "./catalog";

// A composer file part as a run's image attachment (a data URL).
export type Attachment = {
  filename: string;
  media_type: string;
  data_url: string;
};

type SessionRef = {
  selected: string;
  owned: boolean;
  sessions: Session[];
};

export function useChatAdapter({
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
}: {
  catalog: Catalog | null;
  open: (id: string) => Promise<void> | void;
  refresh: () => void;
  setState: Dispatch<SetStateAction<State>>;
  error: (e: unknown) => void;
  latest: MutableRefObject<SessionRef>;
  ended: MutableRefObject<Set<string>>;
  active: MutableRefObject<string[]>;
  following: MutableRefObject<boolean>;
  untilEnded: (run: string) => Promise<void>;
}) {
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
  return { adapter, stop };
}
