// The run state and transcript model, and the presenter that turns harness
// events into it: a port of coding_agent/tui/events.py (EventPresenter,
// UiRunState) and of the transcript operations in process.py, so the same
// events put the same rows on screen as the Textual interface.

import type { UiCard } from "./cards.ts"
import type { Payload, RichRow } from "./api.ts"
import { lookup } from "./text.ts"
import { createWidget, updateWidget, type Widget } from "./widgets/widget.ts"

type Phase = "idle" | "thinking" | "streaming" | "tool" | "paused" | "waiting"
type Tone = "info" | "warning" | "error" | "success"


type Metrics = {
  promptTokens: number
  completionTokens: number
  reasoningTokens: number
  totalTokens: number
  cumulativeTokens: number
  estimated: boolean
  contextLimit: number | null
  contextLeft: number | null
  tokensUsed: number
  utilization: number | null
  sessionCost: number
}

type ToolCall = {
  id: string
  name: string
  args: Record<string, unknown>
  raw: string
  status: "preparing" | "running" | "done" | "failed"
  result: string
  verb: string
  reason: string
  exitCode: number | null
  duration: number | null
  // The protocol's summary of a finished call: lines, matches, added, removed, start_line.
  summary: Payload | null
  // From a folded snapshot (resumed history): its row text, computed by the server.
  label: string
  detail: string
  resultText: string
  // A finished call as the server needs it to draw the card's body and details.
  record: Payload | null
  // The last lines a running Bash command printed, and the line it is still writing.
  tail: { stream: string; text: string }[]
  partial: { stream: string; text: string }
  startedAt: number
  // Whether the card is open in the transcript, and its body as the server rendered it.
  expanded: boolean
  body: RichRow[] | null
}

type Thinking = {
  mode: "text" | "churning" | "working"
  text: string
  verb: string
  since: number
  detail: string
  visible: boolean
}

type Item =
  | { kind: "user"; text: string }
  | { kind: "notice"; text: string; tone: Tone }
  | { kind: "thinking"; thinking: Thinking }
  | { kind: "tool"; call: ToolCall }
  | { kind: "group"; calls: ToolCall[]; expanded: boolean }
  | { kind: "assistant"; text: string; streaming: boolean }
  | { kind: "summary"; verb: string; duration: string; calls: ToolCall[]; expanded: boolean }
  | { kind: "complete"; title: string }
  | { kind: "runSummary"; label: string; text: string; event: string }
  | { kind: "widget"; widget: Widget }
  | { kind: "ui"; card: UiCard }

type Process = { kind: "process"; items: Item[]; completed: boolean; thinking: Thinking }
type Entry = Item | Process

type Question = {
  requestId: string
  question: string
  choices: string[]
  kind: string
  tool: string
  selected: number
  descriptions: Record<string, string>
  // Several choices can be checked with Space; the answer is a JSON list of them.
  multi: boolean
  fallback: string
  widget: Widget | null
}

const CHURNING_VERBS = [
  "Thinking", "Cooking", "Noodling", "Pondering", "Wandering", "Tinkering", "Musing", "Orbiting", "Whisking",
  "Grooving", "Spelunking", "Percolating", "Ruminating", "Concocting", "Meandering", "Incubating", "Harmonizing",
  "Forging", "Sketching", "Vibing", "Stargazing", "Brewing", "Marinating", "Gallivanting", "Pontificating",
  "Combobulating", "Enchanting", "Moonwalking", "Reticulating", "Wrangling",
]

const COMPLETION_VERBS = [
  "Stargazed", "Cooked", "Pondered", "Noodled", "Wandered", "Tinkered", "Mused", "Orbited", "Whisked", "Grooved",
  "Spelunked", "Percolated", "Ruminated", "Concocted", "Meandered", "Incubated", "Harmonized", "Forged", "Sketched",
  "Vibed",
]

const EXPLORE_TOOLS = new Set(["read_file", "search", "web_search"])
const TAIL_LINES = 6
const TAIL_CHARS = 4096

function newCall(id: string, name: string): ToolCall {
  return {
    id, name, args: {}, raw: "", status: "preparing", result: "", verb: "", reason: "",
    exitCode: null, duration: null, summary: null, label: "", detail: "", resultText: "", record: null,
    tail: [], partial: { stream: "stdout", text: "" }, startedAt: performance.now() / 1000, expanded: false, body: null,
  }
}

// A finished call as the server's tool route takes it.
function recordOf(call: ToolCall): Payload {
  if (call.record !== null) {
    return call.record
  }
  return {
    call_id: call.id,
    tool_name: call.name,
    arguments: call.args,
    raw_arguments: call.raw,
    result: call.result,
    status: call.status,
    exit_code: call.exitCode,
    duration: call.duration,
    summary: call.summary,
  }
}

// A folded snapshot or record from resumed history, as a call.
function callFromHistory(entry: Payload): ToolCall {
  const record = (entry.record ?? null) as Payload | null
  const call = newCall(String(entry.id ?? record?.call_id ?? "tool"), String(entry.name ?? record?.tool_name ?? "tool"))
  call.status = (String(entry.status ?? record?.status ?? "done") as ToolCall["status"])
  call.label = String(entry.label ?? "")
  call.detail = String(entry.detail ?? "")
  call.resultText = String(entry.result ?? "")
  call.verb = String(entry.verb ?? "")
  call.reason = String(entry.reason ?? "")
  if (record !== null) {
    call.record = record
    call.args = (record.arguments ?? {}) as Record<string, unknown>
    call.raw = String(record.raw_arguments ?? "")
    call.result = String(record.result ?? "")
    call.exitCode = typeof record.exit_code === "number" ? record.exit_code : null
    call.duration = typeof record.duration === "number" ? record.duration : null
    call.summary = (record.summary ?? null) as Payload | null
  }
  return call
}

function pick<T>(items: readonly T[]) {
  return items[Math.floor(Math.random() * items.length)]
}

function emptyMetrics(): Metrics {
  return {
    promptTokens: 0,
    completionTokens: 0,
    reasoningTokens: 0,
    totalTokens: 0,
    cumulativeTokens: 0,
    estimated: false,
    contextLimit: null,
    contextLeft: null,
    tokensUsed: 0,
    utilization: null,
    sessionCost: 0,
  }
}

function duration(seconds: number) {
  let rest = Math.max(0, Math.floor(seconds))
  const hours = Math.floor(rest / 3600)
  rest -= hours * 3600
  const minutes = Math.floor(rest / 60)
  rest -= minutes * 60
  if (hours) {
    return `${hours}h ${minutes}m ${rest}s`
  }
  if (minutes) {
    return `${minutes}m ${rest}s`
  }
  return `${rest}s`
}

function compactTokens(value: number) {
  for (const [divisor, suffix] of [
    [1_000_000, "M"],
    [1_000, "k"],
  ] as const) {
    if (value >= divisor) {
      return (value / divisor).toFixed(2).replace(/0+$/, "").replace(/\.$/, "") + suffix
    }
  }
  return String(value)
}

function grouped(value: number) {
  const whole = Math.trunc(value)
  const digits = String(Math.abs(whole)).replace(/\B(?=(\d{3})+(?!\d))/g, ",")
  return whole < 0 ? `-${digits}` : digits
}

function previewText(value: unknown, limit = 160) {
  const text = (typeof value === "string" ? value : JSON.stringify(value) ?? "").split(/\s+/).join(" ").trim()
  return text.length <= limit ? text : `${text.slice(0, limit)}…`
}

function parseJson(raw: string) {
  try {
    const value = JSON.parse(raw)
    return value && typeof value === "object" && !Array.isArray(value) ? (value as Record<string, unknown>) : null
  } catch {
    return null
  }
}

function createState() {
  const state = {
    phase: "idle" as Phase,
    detail: "",
    model: "",
    turn: null as number | null,
    metrics: emptyMetrics(),
    entries: [] as Entry[],
    process: null as Process | null,
    assistant: null as Extract<Item, { kind: "assistant" }> | null,
    openGroup: null as Extract<Item, { kind: "group" }> | null,
    tools: new Map<string, ToolCall>(),
    widgets: new Map<string, Widget>(),
    question: null as Question | null,
    banner: null as { title: string; hint: string; until: number } | null,
    busy: false,
    streamText: "",
    assistantOpen: false,
    startedTs: null as number | null,
    startedAt: null as number | null,
    modelTurns: new Set<number>(),
    toolExecutions: new Set<string>(),
    usageEstimated: false,
    elapsed: null as number | null,
    version: 0,
    // The show_ui interfaces by call, and the one waiting for the user that should take the keys.
    cards: new Map<string, UiCard>(),
    focusCard: null as UiCard | null,
  }

  const now = () => performance.now() / 1000

  function changed() {
    state.version++
  }

  function mountTranscript(item: Entry) {
    state.entries.push(item)
  }

  function ensureProcess(text = "Thinking…") {
    if (state.process === null) {
      const thinking: Thinking = { mode: "text", text, verb: "Thinking", since: now(), detail: "", visible: true }
      state.process = { kind: "process", items: [{ kind: "thinking", thinking }], completed: false, thinking }
      mountTranscript(state.process)
    }
    return state.process
  }

  function processItem(item: Item) {
    const process = ensureProcess()
    closeGroup()
    process.items.push(item)
  }

  function closeGroup() {
    if (state.openGroup !== null) {
      state.openGroup.expanded = false
      state.openGroup = null
    }
  }

  function setThinking(text: string) {
    if (state.process === null) {
      ensureProcess(text)
      return
    }
    const thinking = state.process.thinking
    thinking.mode = "text"
    thinking.text = text
  }

  function hideThinking() {
    if (state.process !== null) {
      state.process.thinking.visible = false
    }
  }

  function setChurning() {
    const process = ensureProcess("Churning")
    const thinking = process.thinking
    thinking.visible = true
    thinking.mode = "churning"
    thinking.verb = pick(CHURNING_VERBS)
    thinking.since = now()
    // Keep the live status below the work it describes.
    const index = process.items.findIndex((item) => item.kind === "thinking")
    if (index >= 0 && index !== process.items.length - 1) {
      const [item] = process.items.splice(index, 1)
      process.items.push(item)
    }
  }

  function setWorking(detail: string) {
    const process = ensureProcess("Working")
    process.thinking.visible = true
    process.thinking.mode = "working"
    process.thinking.detail = detail
  }

  function setAssistant(text: string, isNew = false) {
    if (isNew || state.assistant === null) {
      hideThinking()
      state.assistant = { kind: "assistant", text, streaming: true }
      if (state.process !== null && !state.process.completed) {
        processItem(state.assistant)
      } else {
        mountTranscript(state.assistant)
      }
    } else {
      state.assistant.text = text
      state.assistant.streaming = true
    }
  }

  function finishAssistant() {
    if (state.assistant !== null) {
      state.assistant.streaming = false
    }
  }

  function placeWidget(widget: Widget) {
    const item: Item = { kind: "widget", widget }
    if (state.busy && state.process !== null && !state.process.completed) {
      hideThinking()
      processItem(item)
    } else {
      mountTranscript(item)
    }
  }

  // A widget the agent declared: a new card, or the same id redrawn in place.
  function showWidget(spec: unknown, reset: boolean) {
    const id = spec && typeof spec === "object" ? String((spec as Payload).id ?? "") : ""
    const existing = id ? state.widgets.get(id) : undefined
    if (existing !== undefined) {
      updateWidget(existing, spec, reset)
      return
    }
    const widget = createWidget(spec)
    if (widget !== null) {
      state.widgets.set(widget.id, widget)
      placeWidget(widget)
    }
  }

  function addNotice(text: string, tone: Tone = "info") {
    const notice: Item = { kind: "notice", text, tone }
    if (state.busy && state.process !== null) {
      processItem(notice)
    } else {
      mountTranscript(notice)
    }
  }

  function showBanner(title: string, hint = "Press ctrl+q to quit the app", seconds = 3.2) {
    state.banner = { title, hint, until: now() + seconds }
  }

  function updateTool(call: ToolCall) {
    const process = state.process
    if ((call.name === "widget" || call.name === "generative_ui") && call.status !== "failed") {
      return
    }
    if (!EXPLORE_TOOLS.has(call.name)) {
      if (process !== null && process.completed && (call.status === "done" || call.status === "failed")) {
        absorbLate(call)
        return
      }
      if (!process?.items.some((item) => item.kind === "tool" && item.call === call)) {
        hideThinking()
        processItem({ kind: "tool", call })
      }
      return
    }
    if (process !== null && process.completed) {
      absorbLate(call)
      return
    }
    for (const entry of process?.items ?? []) {
      if (entry.kind === "group" && entry.calls.includes(call)) {
        return
      }
    }
    hideThinking()
    let group = state.openGroup
    if (group === null || !group.calls.every((item) => EXPLORE_TOOLS.has(item.name))) {
      group = { kind: "group", calls: [], expanded: false }
      processItem(group)
      state.openGroup = group
    }
    group.calls.push(call)
  }

  function absorbLate(call: ToolCall) {
    const summary = state.process?.items.find((item) => item.kind === "summary")
    if (summary && summary.kind === "summary" && !summary.calls.includes(call)) {
      summary.calls.push(call)
    }
  }

  function finishProcess(title: string, collapse: boolean, verb = "", time = "") {
    closeGroup()
    const process = state.process
    if (process === null || process.completed) {
      return
    }
    process.completed = true
    process.thinking.visible = false
    if (collapse) {
      foldIntoSummary(process, verb, time)
    }
    process.items.push({ kind: "complete", title })
  }

  // Collect tool rows into one "Verb for 2s" row before the final reply.
  function foldIntoSummary(process: Process, verb: string, time: string) {
    const assistants = process.items.filter((item) => item.kind === "assistant")
    const last = assistants[assistants.length - 1]
    const calls: ToolCall[] = []
    const kept: Item[] = []
    for (const item of process.items) {
      if (item.kind === "tool") {
        calls.push(item.call)
      } else if (item.kind === "group" || item.kind === "summary") {
        calls.push(...item.calls)
      } else if (item.kind === "assistant" && item !== last) {
        continue
      } else {
        kept.push(item)
      }
    }
    process.items = kept
    if (!calls.length) {
      return
    }
    const summary: Item = { kind: "summary", verb: verb || pick(COMPLETION_VERBS), duration: time, calls, expanded: false }
    const index = last ? process.items.indexOf(last) : -1
    if (index >= 0) {
      process.items.splice(index, 0, summary)
    } else {
      process.items.push(summary)
    }
  }

  function completedText() {
    const m = state.metrics
    const elapsed = state.elapsed !== null ? duration(state.elapsed) : "—"
    const estimate = m.estimated ? "~" : ""
    const models = state.modelTurns.size
    const tools = state.toolExecutions.size
    return (
      `${elapsed} (↑${estimate}${compactTokens(m.promptTokens)} ↓${estimate}${compactTokens(m.completionTokens)})` +
      ` · ${models} model call${models !== 1 ? "s" : ""}` +
      ` · ${tools} tool call${tools !== 1 ? "s" : ""}`
    )
  }

  function usageText(prefix = "Thinking") {
    const m = state.metrics
    if (!(m.promptTokens || m.completionTokens)) {
      return state.turn !== null ? `${prefix} · turn ${state.turn + 1}` : prefix
    }
    const estimate = m.estimated ? "~" : ""
    let text = `${prefix} · ${estimate}${grouped(m.promptTokens)} in / ${estimate}${grouped(m.completionTokens)} out`
    if (m.reasoningTokens) {
      text += ` · ${grouped(m.reasoningTokens)} reasoning`
    }
    return text
  }

  function updateUsage(payload: Payload) {
    const m = state.metrics
    m.promptTokens = Number(payload.prompt_tokens ?? 0) || 0
    m.completionTokens = Number(payload.completion_tokens ?? 0) || 0
    m.reasoningTokens = Number(payload.reasoning_tokens ?? 0) || 0
    m.totalTokens = Number(payload.total_tokens ?? 0) || 0
    m.cumulativeTokens = Number(payload.cumulative_tokens ?? 0) || m.totalTokens
    m.estimated = Boolean(payload.estimated)
    if (typeof payload.session_cost === "number") {
      m.sessionCost = payload.session_cost
    }
  }

  function updateContext(payload: Payload) {
    const m = state.metrics
    const limit = payload.context_limit
    const left = payload.context_left
    const used = payload.tokens_used
    m.contextLimit = typeof limit === "number" ? limit : null
    m.contextLeft = typeof left === "number" ? left : null
    if (typeof used === "number") {
      m.tokensUsed = used
    }
    m.utilization = typeof payload.utilization === "number" ? payload.utilization : null
  }

  function callFor(payload: Payload) {
    const id = String(payload.tool_call_id ?? "tool")
    let call = state.tools.get(id)
    if (call === undefined) {
      call = newCall(id, String(payload.tool_name ?? "tool"))
      state.tools.set(id, call)
    }
    return call
  }

  function applyArgs(call: ToolCall, args: Record<string, unknown>) {
    const copy = { ...args }
    const activity = copy.activity
    delete copy.activity
    if (activity && typeof activity === "object") {
      const value = activity as Record<string, unknown>
      call.verb = typeof value.verb === "string" ? value.verb.trim() : ""
      const reason = value.reason ?? value.goal
      call.reason = typeof reason === "string" ? reason.trim() : ""
    }
    call.args = copy
  }

  const handlers: Record<string, (payload: Payload) => void> = {
    run_started(payload) {
      state.phase = "thinking"
      state.detail = "starting"
      state.model = String(payload.model_id ?? state.model)
      state.turn = null
      const previous = state.metrics
      state.metrics = { ...emptyMetrics(), contextLimit: previous.contextLimit, contextLeft: previous.contextLeft, tokensUsed: previous.tokensUsed, utilization: previous.utilization, sessionCost: previous.sessionCost }
      state.startedAt = now()
      state.startedTs = typeof payload.ts === "number" ? payload.ts : null
      state.elapsed = null
      state.modelTurns.clear()
      state.toolExecutions.clear()
      state.usageEstimated = false
      state.assistantOpen = false
      setThinking("Thinking…")
    },
    run_completed(payload) {
      const stored = payload.elapsed_seconds
      if (typeof stored === "number") {
        state.elapsed = Math.max(0, stored)
      } else if (state.startedTs !== null && typeof payload.ts === "number") {
        state.elapsed = Math.max(0, payload.ts - state.startedTs)
      } else if (state.startedAt !== null) {
        state.elapsed = Math.max(0, now() - state.startedAt)
      }
      const verb = String(payload.completion_verb ?? "") || pick(COMPLETION_VERBS)
      const usage = (payload.usage ?? {}) as Payload
      if (Object.keys(usage).length) {
        updateUsage({ ...usage, cumulative_tokens: usage.total_tokens ?? 0, estimated: state.usageEstimated })
      }
      if (payload.context && typeof payload.context === "object") {
        updateContext(payload.context as Payload)
      }
      state.phase = "idle"
      state.detail = "ready"
      const completed = completedText()
      const final = String(payload.output_text ?? "")
      if (final) {
        setAssistant(final)
      }
      finishAssistant()
      setThinking(completed)
      finishProcess(completed, true, verb, state.elapsed !== null ? duration(state.elapsed) : "")
      state.assistantOpen = false
    },
    run_summary(payload) {
      const summary = String(payload.summary ?? "").trim()
      if (!summary) {
        return
      }
      const label = String(payload.label ?? "summary so far").trim() || "summary so far"
      const item: Item = { kind: "runSummary", label, text: summary, event: "run_summary" }
      if (state.busy && state.process !== null) {
        processItem(item)
      } else {
        mountTranscript(item)
      }
    },
    run_failed(payload) {
      state.phase = "idle"
      state.detail = "failed"
      setThinking("Stopped with an error")
      let message = String(payload.message ?? payload.error ?? "").trim() || "The run failed."
      const lowered = message.toLowerCase()
      if (lowered.includes("bad_record_mac") || lowered.includes("bad record mac")) {
        message = "SSL connection failed · bad record mac. Try the turn again."
      } else if (lowered.includes("ssl") || lowered.includes("certificate")) {
        message = `SSL connection failed · ${message}`
      }
      showBanner(message)
      const flat = String(payload.message ?? "").split(/\s+/).join(" ").trim()
      finishProcess(flat ? `Stopped with an error: ${flat.slice(0, 500)}` : "Stopped with an error", false)
    },
    run_cancelled(payload) {
      state.phase = "idle"
      state.detail = "cancelled"
      setThinking("Cancelled")
      const reason = String(payload.reason ?? "Cancelled").replace(/_/g, " ")
      showBanner(reason.slice(0, 1).toUpperCase() + reason.slice(1), "esc already pressed")
      finishProcess("Cancelled", false)
    },
    run_limit_exceeded(payload) {
      state.phase = "idle"
      state.detail = "limit exceeded"
      setThinking("Stopped at a run limit")
      showBanner(String(payload.message ?? `Harness exceeded ${String(payload.limit ?? "run limit")}`))
      finishProcess("Stopped at a run limit", false)
    },
    turn_started(payload) {
      const turn = Number(payload.turn ?? 0) || 0
      state.modelTurns.add(turn)
      state.turn = turn
      state.phase = "thinking"
      state.detail = `turn ${turn}`
      state.assistantOpen = false
      setChurning()
    },
    turn_completed(payload) {
      state.detail = payload.had_tool_calls ? "running tools" : "finishing"
      if (!payload.had_tool_calls) {
        finishAssistant()
        state.assistantOpen = false
      }
    },
    model_retry_scheduled(payload) {
      const after = Number(payload.retry_after ?? 0)
      const attempt = Number(payload.attempt ?? 1)
      const reason = String(payload.reason ?? "rate_limit")
      const labels: Record<string, string> = {
        rate_limit: "rate limited",
        ssl_mac_error: "SSL MAC error",
        ssl_error: "SSL error",
        server_error: "server error",
        stream_error: "stream error",
        connection_error: "connection error",
        timeout: "timed out",
      }
      const label = lookup(labels, reason, reason.replace(/_/g, " "))
      const delay = after < 10 && !Number.isInteger(after) ? `${after.toFixed(1)}s` : `${after.toFixed(0)}s`
      state.phase = "thinking"
      state.detail = `${label}; retrying in ${delay}`
      setWorking(`${label.slice(0, 1).toUpperCase()}${label.slice(1)} · retrying in ${delay} · attempt ${attempt}`)
    },
    text_delta(payload) {
      const delta = String(payload.delta ?? "")
      if (!delta) {
        return
      }
      const isNew = !state.assistantOpen
      if (isNew) {
        state.streamText = ""
      }
      state.streamText += delta
      state.phase = "streaming"
      state.detail = "streaming"
      state.assistantOpen = true
      setAssistant(state.streamText, isNew)
    },
    tool_call_started(payload) {
      finishAssistant()
      state.assistantOpen = false
      const call = callFor(payload)
      call.name = String(payload.tool_name ?? call.name)
      state.phase = "tool"
      state.detail = `preparing ${call.name}`
    },
    tool_call_delta(payload) {
      const call = callFor(payload)
      call.raw += String(payload.delta ?? "")
      state.phase = "tool"
      const parsed = parseJson(call.raw)
      if (parsed) {
        applyArgs(call, parsed)
      }
      updateTool(call)
    },
    tool_call_arguments(payload) {
      if (typeof payload.arguments !== "string") {
        return
      }
      const call = callFor(payload)
      call.raw = payload.arguments
      const parsed = parseJson(call.raw)
      if (parsed) {
        applyArgs(call, parsed)
      }
      state.phase = "tool"
      updateTool(call)
    },
    tool_execution_started(payload) {
      const call = callFor(payload)
      state.toolExecutions.add(call.id)
      call.name = String(payload.tool_name ?? call.name)
      call.status = "running"
      if (payload.arguments && typeof payload.arguments === "object") {
        applyArgs(call, payload.arguments as Record<string, unknown>)
      }
      state.phase = "tool"
      state.detail = `running ${call.name}`
      updateTool(call)
      const card = cardOf(call, "live")
      if (card !== null) {
        processItem({ kind: "ui", card })
      }
    },
    tool_execution_completed(payload) {
      const call = callFor(payload)
      state.phase = "thinking"
      state.detail = `finished ${call.name}`
      const status = String(payload.status ?? "")
      call.status = ["error", "cancelled", "timeout"].includes(status) || (!status && String(payload.result ?? "").startsWith("error:")) ? "failed" : "done"
      call.result = String(payload.result ?? "")
      call.duration = typeof payload.duration_ms === "number" ? payload.duration_ms / 1000 : Math.max(0, performance.now() / 1000 - call.startedAt)
      call.exitCode = typeof payload.exit_code === "number" ? payload.exit_code : null
      call.summary = payload.summary && typeof payload.summary === "object" ? (payload.summary as Payload) : null
      call.body = null
      updateTool(call)
    },
    tool_execution_output(payload) {
      const chunk = String(payload.delta ?? "")
      if (!chunk) {
        return
      }
      const call = callFor(payload)
      const stream = payload.stream === "stderr" ? "stderr" : "stdout"
      // A stream switch ends the partial line; only the newest characters of a long line are kept.
      if (call.partial.text && stream !== call.partial.stream) {
        call.tail.push(call.partial)
        call.partial = { stream, text: "" }
      }
      const lines = (call.partial.text + chunk).split("\n")
      call.partial = { stream, text: lines.pop()!.slice(-TAIL_CHARS) }
      for (const line of lines.slice(-TAIL_LINES)) {
        call.tail.push({ stream, text: line.slice(-TAIL_CHARS) })
      }
      call.tail = call.tail.slice(-TAIL_LINES)
    },
    usage(payload) {
      state.usageEstimated ||= Boolean(payload.estimated)
      updateUsage(payload)
      setThinking(usageText())
    },
    context(payload) {
      updateContext(payload)
    },
    context_warning(payload) {
      const left = payload.context_left
      addNotice(typeof left === "number" ? `Context is running low · ${grouped(left)} tokens left` : "Context is running low", "warning")
    },
    context_image_projection(payload) {
      addNotice(String(payload.message ?? "Older images omitted; originals retained."), "warning")
    },
    compaction_started(payload) {
      state.detail = "compacting context"
      showBanner(`Starting compaction · ${String(payload.message_count ?? "?")} messages`, "", 3600)
    },
    compaction_completed(payload) {
      let text = `Compacted · ${String(payload.message_count_before ?? "?")} → ${String(payload.message_count_after ?? "?")} messages`
      const before = payload.estimated_tokens_before
      const after = payload.estimated_tokens_after
      if (typeof before === "number" && typeof after === "number") {
        text += ` · ~${grouped(before)} → ~${grouped(after)} tokens`
      }
      if (typeof after === "number") {
        state.metrics.tokensUsed = after
      }
      showBanner(text)
    },
    paused() {
      state.phase = "paused"
      state.detail = "paused"
      setThinking("Paused")
    },
    resumed() {
      state.phase = "thinking"
      state.detail = "resumed"
      setThinking("Resuming…")
    },
    message_injected(payload) {
      if (payload.source === "subagent") {
        return
      }
      addNotice(`Injected ${String(payload.role ?? "user")} message · ${previewText(payload.content ?? "")}`)
    },
    waiting_for_children(payload) {
      const count = Array.isArray(payload.child_ids) ? payload.child_ids.length : 0
      state.phase = "waiting"
      state.detail = `waiting for ${count} subagent${count !== 1 ? "s" : ""}`
      setWorking(state.detail)
    },
    child_progress(payload) {
      addNotice(String(payload.message ?? "Child progress"), "warning")
    },
    subagent_step(payload) {
      state.detail = `subagent turn ${String(payload.turn ?? 1)}`
    },
    config_changed(payload) {
      const approvals = payload.approvals as Payload | undefined
      if (approvals && typeof approvals.mode === "string" && approvals.mode) {
        addNotice(`Approvals · ${approvals.mode.replace(/_/g, " ")}`)
      }
      if (typeof payload.addons === "string" && payload.addons) {
        addNotice(payload.addons)
      }
    },
    question_asked(payload) {
      state.phase = "paused"
      state.detail = "waiting for user"
      if (payload.ui_spec && typeof payload.ui_spec === "object") {
        // A waiting show_ui interface: the card takes the answer, not the composer.
        const call = callFor(payload)
        if (!Object.keys(call.args).length) {
          call.args = { title: payload.ui_title ?? payload.question, spec: payload.ui_spec, wait: true }
        }
        let card = state.cards.get(call.id) ?? null
        if (card === null) {
          card = cardOf(call, "waiting")
          if (card !== null) {
            processItem({ kind: "ui", card })
          }
        }
        if (card !== null) {
          card.requestId = String(payload.request_id ?? "")
          card.status = "waiting"
          state.focusCard = card
        }
        return
      }
      let question = String(payload.question ?? "")
      const kind = String(payload.kind ?? "")
      if (kind === "approval" && typeof payload.bytes === "number") {
        question = `${question} (${grouped(payload.bytes)} bytes)`
      }
      const choices = Array.isArray(payload.choices) ? payload.choices.map(String) : []
      const fallback = String(payload.default ?? "")
      const header = String(payload.question_header ?? "")
      const count = payload.question_count
      const index = payload.question_index
      const progress = typeof count === "number" && count > 1 ? `Question ${String(index)}/${count} · ` : ""
      const descriptions: Record<string, string> = {}
      for (const option of Array.isArray(payload.question_options) ? payload.question_options : []) {
        const value = option as Payload
        descriptions[String(value.label ?? "")] = [value.description, value.preview].filter(Boolean).map(String).join("\n")
      }
      state.question = {
        requestId: String(payload.request_id ?? ""),
        question: `${progress}${header ? `${header} · ` : ""}${question}`,
        choices,
        kind,
        tool: String(payload.tool_name ?? ""),
        selected: Math.max(0, choices.indexOf(fallback)),
        descriptions,
        multi: Boolean(payload.multi_select),
        fallback,
        widget: null,
      }
      if (kind === "generative_ui") {
        const widget = createWidget(payload.ui, "ask", String(payload.request_id ?? ""))
        if (widget !== null) {
          state.question.widget = widget
          placeWidget(widget)
        }
      }
    },
    widget_shown(payload) {
      showWidget(payload.widget, payload.widget && typeof payload.widget === "object" ? (payload.widget as Payload).reset === true : false)
    },
    widget_removed(payload) {
      const widget = state.widgets.get(String(payload.id ?? ""))
      if (widget !== undefined) {
        widget.status = "closed"
      }
    },
  }

  function handle(event: string, payload: Payload) {
    if (payload.parent_id) {
      // Subagent events belong to its own card, which this client does not draw yet.
      changed()
      return
    }
    const handler = lookup<((payload: Payload) => void) | null>(handlers, event, null)
    if (handler !== null) {
      handler(payload)
    } else if (!["artifact_created", "artifact_updated", "artifact_deleted", "agent_spawned", "agent_completed", "agent_failed", "reasoning_delta", "auto_decision"].includes(event)) {
      addNotice(`${event} · ${previewText(payload)}`)
    }
    changed()
  }

  // The card a show_ui call draws, kept by call id so a resumed or repeated event finds it again.
  function cardOf(call: ToolCall, status: UiCard["status"]): UiCard | null {
    if (call.name !== "show_ui" || !call.args.spec || typeof call.args.spec !== "object") {
      return null
    }
    const existing = state.cards.get(call.id)
    if (existing !== undefined) {
      return existing
    }
    let spec = call.args.spec as Record<string, unknown>
    if (status === "done" && call.result.startsWith("{")) {
      // A resumed card shows what the user left in it: the state its answer carried back.
      try {
        const answer = JSON.parse(call.result) as { state?: unknown }
        if (answer.state && typeof answer.state === "object") {
          spec = { ...spec, state: answer.state }
        }
      } catch {
        // An answer typed as text leaves the card as the model drew it.
      }
    }
    const card: UiCard = { id: call.id, title: String(call.args.title ?? ""), spec, requestId: "", status }
    state.cards.set(call.id, card)
    return card
  }

  // A prompt the user just sent: the row, and a fresh run state.
  function startTurn(text: string) {
    state.assistant = null
    state.process = null
    state.tools.clear()
    state.openGroup = null
    mountTranscript({ kind: "user", text })
    setThinking("Thinking…")
    state.busy = true
    changed()
  }

  // A resumed conversation, as the server rebuilt it from the saved history. Textual loads it
  // after the switch: the history goes above what was written meanwhile, and the notice last.
  function loadHistory(items: Payload[], sessionId: string) {
    const meanwhile = state.entries
    state.entries = []
    for (const item of items) {
      const kind = String(item.kind ?? "")
      const calls = () =>
        ((item.entries ?? []) as Payload[]).filter((entry) => entry.kind === "call").map(callFromHistory)
      if (kind === "user") {
        mountTranscript({ kind: "user", text: String(item.text ?? "") })
      } else if (kind === "assistant") {
        mountTranscript({ kind: "assistant", text: String(item.text ?? ""), streaming: false })
      } else if (kind === "group") {
        mountTranscript({ kind: "group", calls: calls(), expanded: false })
      } else if (kind === "summary") {
        const folded = calls()
        // A folded run keeps its interfaces above the fold, as a live run leaves them.
        for (const call of folded) {
          const card = cardOf(call, "done")
          if (card !== null) {
            mountTranscript({ kind: "ui", card })
          }
        }
        mountTranscript({ kind: "summary", verb: String(item.verb ?? ""), duration: String(item.duration ?? ""), calls: folded.filter((call) => call.name !== "widget"), expanded: false })
        folded.filter((call) => call.name === "widget" && call.status !== "failed").forEach((call) => replayWidget(call.args))
      } else if (kind === "tool") {
        const call = callFromHistory({ record: item.record, verb: item.verb, reason: item.reason })
        state.tools.set(call.id, call)
        if ((call.name === "widget" || call.name === "generative_ui") && call.status !== "failed") {
          replayWidget(call.args)
        } else {
          mountTranscript({ kind: "tool", call })
          const card = cardOf(call, "done")
          if (card !== null) {
            mountTranscript({ kind: "ui", card })
          }
        }
      } else if (kind === "notice") {
        mountTranscript({ kind: "notice", text: String(item.text ?? ""), tone: (String(item.tone ?? "info") as Tone) })
      }
    }
    state.entries.push(...meanwhile)
    mountTranscript({ kind: "notice", text: `Resumed session · ${sessionId}`, tone: "info" })
    changed()
  }

  function replayWidget(args: Record<string, unknown>) {
    if (args.remove === true) {
      const widget = state.widgets.get(String(args.id ?? ""))
      if (widget !== undefined) {
        widget.status = "closed"
      }
      return
    }
    showWidget(args, args.reset === true)
  }

  // An empty transcript and run state, for a cleared screen or another session.
  function reset() {
    state.entries = []
    state.process = null
    state.assistant = null
    state.openGroup = null
    state.tools.clear()
    state.widgets.clear()
    state.question = null
    state.streamText = ""
    state.assistantOpen = false
    state.cards.clear()
    state.focusCard = null
    changed()
  }

  function endTurn() {
    state.busy = false
    changed()
  }

  return { addNotice, changed, endTurn, handle, loadHistory, reset, showBanner, startTurn, state }
}

type AppState = ReturnType<typeof createState>

export { compactTokens, createState, duration, EXPLORE_TOOLS, grouped, recordOf }
export type { AppState, Entry, Item, Metrics, Phase, Process, Question, Thinking, ToolCall }
