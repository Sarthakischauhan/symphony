// The client side of the Symphony server: the routes `symphony web` serves,
// used by a terminal. A session's events arrive over SSE from
// GET /api/sessions/<id>/events; prompts, answers and interrupts go back as
// JSON to core_server's run routes.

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

type Info = { path: string; display: string; name: string; branch: string }

class ServerError extends Error {}

function createClient(origin: string, token: string) {
  const headers = { "x-symphony-token": token, "content-type": "application/json" }
  let sessionId = ""
  let cursor = ""
  let runId = ""
  const waiting = new Map<string, (done: Payload) => void>()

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
    const response = await fetch(`${origin}/api/sessions/${sessionId}/events?after=${encodeURIComponent(cursor)}`, {
      headers: { "x-symphony-token": token, accept: "text/event-stream" },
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
        const settle = waiting.get(String(payload.run_id ?? ""))
        if (settle) {
          waiting.delete(String(payload.run_id))
          settle(payload)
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
  async function run(message: string) {
    const accepted = await request("POST", "/api/runs", { message, session_id: sessionId })
    const id = String(accepted.run_id)
    runId = id
    const done = await new Promise<Payload>((resolve) => waiting.set(id, resolve))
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

  return {
    answer,
    follow,
    info: async () => (await request("GET", "/api/info")) as unknown as Info,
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
export type { Client, Info, Payload, Welcome }
