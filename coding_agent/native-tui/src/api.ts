// The client side of the Symphony server: the routes `symphony web` serves,
// used by a terminal. A session's events arrive over SSE from
// GET /api/sessions/<id>/events; prompts, answers and interrupts go back as
// JSON to core_server's run routes.

import type { Page } from "./screens.ts"

type Payload = Record<string, unknown>
type Handler = (event: string, payload: Payload) => void

type Welcome = {
  version: string
  agents_md: boolean
  skills: number
  plugins: number
  personality: string
  art: string[]
  model: string
  context_limit: number | null
}

type Info = { path: string; display: string; name: string; branch: string; dirty?: boolean }

type Option = { id: string; label: string; description: string }

type Command = { name: string; usage: string; description: string; argument: string }

type Catalog = {
  commands: Command[]
  models: Option[]
  personalities: Option[]
  efforts: Option[]
  supports_effort: boolean
  current: { model: string; personality: string; effort: string }
}

// One row Rich laid out on the server: segments of text with a style.
type RichRow = { t: string; s: { fg?: string; bg?: string; bold?: boolean; italic?: boolean; underline?: boolean; strike?: boolean; dim?: boolean; link?: string } }[]

type ToolViews = {
  card: RichRow[]
  title: RichRow[]
  request: RichRow[]
  facts: RichRow[]
  views: string[]
  view: number
  body: RichRow[]
  plain: string
}

class ServerError extends Error {}

function createClient(origin: string, token: string) {
  const headers = { "x-symphony-token": token, "content-type": "application/json" }
  let sessionId = ""
  let cursor = ""
  let runId = ""
  // Ends the stream in view when the client moves to another session.
  let streaming: AbortController | null = null
  const waiting = new Map<string, (done: Payload) => void>()
  // `done` frames that came before their run() registered (the run ended while its POST was answering).
  const finished = new Map<string, Payload>()

  async function request(method: string, path: string, body?: unknown) {
    let response: Response
    try {
      response = await fetch(origin + path, {
        method,
        headers,
        body: method === "GET" ? undefined : JSON.stringify(body ?? {}),
      })
    } catch (error) {
      throw new ServerError(`Server unreachable at ${origin} (${(error as Error).message})`)
    }
    const text = await response.text()
    if (!response.ok) {
      let detail = text
      try {
        detail = String((JSON.parse(text) as Payload).detail ?? text)
      } catch {}
      throw new ServerError(`${method} ${path}: ${response.status} ${detail}`)
    }
    return text ? (JSON.parse(text) as Payload) : {}
  }

  async function open(model?: string, resume?: string) {
    const body = model ? { model } : {}
    const opened = resume
      ? await request("POST", `/api/sessions/${resume}/resume`, body)
      : await request("POST", "/api/sessions", body)
    sessionId = String(opened.session_id)
    const view = await request("GET", `/api/sessions/${sessionId}`)
    cursor = `${sessionId}:${String(view.hold)}:${Number(view.cursor ?? 0)}`
    return { sessionId, model: String(opened.model ?? "") }
  }

  // Read the session's SSE stream until it ends; `done` frames settle runs.
  async function follow(handle: Handler) {
    const controller = new AbortController()
    streaming = controller
    const response = await fetch(`${origin}/api/sessions/${sessionId}/events?after=${encodeURIComponent(cursor)}`, {
      headers: { "x-symphony-token": token, accept: "text/event-stream" },
      signal: controller.signal,
    })
    if (!response.ok || response.body === null) {
      throw new ServerError(`event stream: ${response.status}`)
    }
    const reader = response.body.getReader()
    const decoder = new TextDecoder()
    let buffer = ""
    let id = ""
    let event = ""
    let data: string[] = []
    const dispatch = () => {
      if (!data.length) {
        return
      }
      if (id) {
        cursor = id
      }
      let frame: Payload = {}
      try {
        frame = JSON.parse(data.join("\n")) as Payload
      } catch {}
      const name = String(frame.event_type ?? event ?? "message")
      const payload = (frame.payload ?? {}) as Payload
      if (name === "done") {
        const run = String(payload.run_id ?? "")
        const settle = waiting.get(run)
        if (settle) {
          waiting.delete(run)
          settle(payload)
        } else {
          // A fast run can end before its POST answers: keep the frame for run() to find.
          finished.set(run, payload)
        }
      } else {
        handle(name, payload)
      }
    }
    for (;;) {
      const { value, done } = await reader.read()
      if (done) {
        break
      }
      buffer += decoder.decode(value, { stream: true })
      let newline = buffer.indexOf("\n")
      while (newline >= 0) {
        const line = buffer.slice(0, newline).replace(/\r$/, "")
        buffer = buffer.slice(newline + 1)
        if (line === "") {
          dispatch()
          id = ""
          event = ""
          data = []
        } else if (!line.startsWith(":")) {
          const colon = line.indexOf(":")
          const field = colon < 0 ? line : line.slice(0, colon)
          const value = colon < 0 ? "" : line.slice(colon + 1).replace(/^ /, "")
          if (field === "id") {
            id = value
          } else if (field === "event") {
            event = value
          } else if (field === "data") {
            data.push(value)
          }
        }
        newline = buffer.indexOf("\n")
      }
    }
    for (const [run, settle] of waiting) {
      settle({ run_id: run, status: "failed", error: "Event stream closed" })
    }
    waiting.clear()
  }

  // Start a prompt; resolves with its `done` frame: run_id, status, error.
  // A turn; with images, through the session's image route, which stages each one for the run.
  async function run(message: string, images: { filename: string; media_type: string; data_url: string }[] = []) {
    const accepted = images.length
      ? await request("POST", `/api/sessions/${sessionId}/runs`, { message, attachments: images })
      : await request("POST", "/api/runs", { message, session_id: sessionId })
    const id = String(accepted.run_id)
    runId = id
    const early = finished.get(id)
    finished.delete(id)
    const done = early ?? (await new Promise<Payload>((resolve) => waiting.set(id, resolve)))
    if (runId === id) {
      runId = ""
    }
    return done
  }

  async function answer(requestId: string, value: string) {
    if (!runId) {
      return false
    }
    try {
      await request("POST", `/api/runs/${runId}/answer`, { request_id: requestId, value })
      return true
    } catch (error) {
      if (String((error as Error).message).includes(": 409 ")) {
        return false
      }
      throw error
    }
  }

  async function interrupt() {
    if (!runId) {
      return false
    }
    const reply = await request("POST", `/api/runs/${runId}/interrupt`, {})
    return Boolean(reply.interrupted)
  }

  // Follow another session from its current end: after /new, /fork or a resume.
  async function useSession(id: string) {
    const view = await request("GET", `/api/sessions/${id}`)
    // Switch in one step, so the stream that restarts reads the new session from its end.
    streaming?.abort()
    streaming = null
    sessionId = id
    cursor = `${id}:${String(view.hold)}:${Number(view.cursor ?? 0)}`
    for (const [run, settle] of waiting) {
      settle({ run_id: run, status: "failed", error: "Session changed" })
    }
    waiting.clear()
    finished.clear()
    runId = ""
  }

  return {
    answer,
    catalog: async (waitForRefresh = false) =>
      (await request("GET", `/api/sessions/${sessionId}/catalog${waitForRefresh ? "?wait_for_refresh=true" : ""}`)) as unknown as Catalog,
    close: async (id: string) => request("POST", `/api/sessions/${id}/close`, {}),
    command: async (command: string, argument: string, width: number, metrics: Record<string, unknown>) =>
      ((await request("POST", `/api/sessions/${sessionId}/command`, { command, argument, width, metrics })).effects ?? []) as Payload[],
    history: async () => (await request("GET", `/api/sessions/${sessionId}/history`)) as unknown as { items: Payload[]; chrome: Payload },
    screen: async (screen: string, argument: string, columns: number, rows: number, state: Record<string, unknown>, action: string) =>
      (await request("POST", sessionId ? `/api/sessions/${sessionId}/screen` : "/api/screen", { screen, argument, columns, rows, state, action })) as unknown as {
        page?: Page
        state?: Record<string, unknown>
        close?: boolean
        effects?: Payload[]
      },
    diagram: async (source: string, width: number) =>
      ((await request("POST", `/api/sessions/${sessionId}/diagram`, { source, width })).rows ?? null) as RichRow[] | null,
    tasks: async () => Number((await request("GET", `/api/sessions/${sessionId}/tasks`)).tasks ?? 0),
    steer: async (text: string) => Boolean((await request("POST", `/api/sessions/${sessionId}/steer`, { text })).accepted),
    children: async (action: string, childId = "", text = "") =>
      (await request("POST", `/api/sessions/${sessionId}/children`, { action, child_id: childId, text })) as unknown as {
        children?: Payload[]
        thread?: { status: string; can_reply: boolean; can_fork: boolean } | null
        effects?: Payload[]
      },
    tool: async (record: Payload, width: number, view = 0, wrap = false) =>
      (await request("POST", `/api/sessions/${sessionId}/tool`, { record, width, view, wrap })) as unknown as ToolViews,
    files: async (query: string, refresh = false) =>
      (await request("GET", `/api/sessions/${sessionId}/files?query=${encodeURIComponent(query)}${refresh ? "&refresh=true" : ""}`)) as unknown as { path: string; description: string }[],
    useSession,
    follow,
    info: async (dirty = false) => (await request("GET", dirty ? "/api/info?dirty=true" : "/api/info")) as unknown as Info,
    interrupt,
    open,
    run,
    get running() {
      return runId !== ""
    },
    get sessionId() {
      return sessionId
    },
    welcome: async () => (await request("GET", `/api/sessions/${sessionId}/welcome`)) as unknown as Welcome,
    sessions: async () => (await request("GET", "/api/sessions")) as unknown as Payload[],
  }
}

type Client = ReturnType<typeof createClient>

export { createClient, ServerError }
export type { Catalog, Client, Command, Info, Option, Payload, RichRow, ToolViews, Welcome }
