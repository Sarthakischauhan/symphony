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
    const run = attachments.length
      ? await api<RunAccepted>(`sessions/${id}/runs`, {
          ...request,
          attachments,
        })
      : await api<RunAccepted>("runs", { ...request, session_id: id });
    if (model) setState((s) => ({ ...s, model }));
    refresh();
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
