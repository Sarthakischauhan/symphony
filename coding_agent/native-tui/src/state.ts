// The run state and transcript model, and the presenter that turns harness
// events into it: a port of coding_agent/tui/events.py (EventPresenter,
// UiRunState) and of the transcript operations in process.py, so the same
// events put the same rows on screen as the Textual interface.

import type { UiCard } from "./ui/cards.ts"
import type { Payload, RichRow } from "./api.ts"
import { lookup } from "./text.ts"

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
  | { kind: "user"; text: string; images?: ImageChip[]; pasted?: string[] }
  | { kind: "notice"; text: string; tone: Tone }
  | { kind: "thinking"; thinking: Thinking }
  | { kind: "tool"; call: ToolCall }
  | { kind: "group"; calls: ToolCall[]; expanded: boolean }
  | { kind: "assistant"; text: string; streaming: boolean }
  | { kind: "summary"; verb: string; duration: string; calls: ToolCall[]; expanded: boolean }
  | { kind: "complete"; title: string }
  | { kind: "runSummary"; label: string; text: string; event: string }
  | { kind: "ui"; card: UiCard }
  | { kind: "reasoning"; thought: Thought }

// A model's reasoning: "Thinking…" while it streams, "Thought 2.4s" once done. A finished run folds
// it into its summary, as a call named "thought" whose detail is the text.
type Thought = { text: string; live: boolean; started: number; updated: number; expanded: boolean }

// An image a user message carries, as its `[Image N]` chip opens it: a path the server reads, or
// the summary the server made of a saved one.
type ImageChip = { number: string; filename: string; mediaType: string; path: string; summary: string }

// A subagent of this session, keyed by its agent id: what the parent's row and the subagent list show,
// and its own transcript, drawn by a presenter of its own (`view`) when the user opens it.
type ChildView = {
  handle: (event: string, payload: Payload) => void
  addUser: (text: string) => void
  settle: (status: string, output: string) => void
  state: unknown
}

type Subagent = {
  id: string
  parentId: string
  label: string
  prompt: string
  status: string
  modelId: string
  toolCallId: string
  sessionId: string
  outputText: string
  view: ChildView
}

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

// Provider labels that repeat the Thought header ("Reasoning summary").
function cleanReasoning(text: string) {
  return text.replace(/^\s*(?:#{1,6}\s*)?(?:\*{1,2}|_{1,2})?\s*reasoning summary\s*(?:\*{1,2}|_{1,2})?\s*\n+/i, "")
}

function thoughtDuration(seconds: number) {
  if (seconds < 10) return `${seconds.toFixed(1)}s`
  if (seconds < 60) return `${Math.round(seconds)}s`
  const minutes = Math.floor(seconds / 60)
  return `${minutes}m ${String(Math.floor(seconds % 60)).padStart(2, "0")}s`
}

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

function createState(subagents: Map<string, Subagent> = new Map()) {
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
    // The generate_ui interfaces by id, and the one waiting for the user that should take the keys.
    cards: new Map<string, UiCard>(),
    focusCard: null as UiCard | null,
    // The thought streaming now, its parts by summary index, and where the next one's clock starts.
    thought: null as Thought | null,
    reasoningParts: new Map<number, string>(),
    thoughtSince: 0,
    // Every subagent of the session (children's children too), shared with their presenters.
    subagents,
    // The subagent that asked the question on screen, if one did.
    questionAgent: "",
    // Spend by model this session (the footer's cost opens it), the session's artifacts (latest
    // version each, by folder) and its live background tasks, as the top bar counts them.
    modelCosts: {} as Record<string, number>,
    artifacts: new Map<string, { title: string; detail: string; path: string; id: string }>(),
    tasks: 0,
  }

  const now = () => performance.now() / 1000

  // reasoning_delta: parts accumulate by summary index; a cumulative snapshot that does not continue
  // its part starts a new thought (Gemini sends one part per event, all at index 0).
  function addReasoning(payload: Payload) {
    const delta = String(payload.delta ?? "")
    if (!delta) {
      return
    }
    const index = Number(payload.summary_index ?? 0) || 0
    const cumulative = String(payload.text ?? "")
    if (cumulative && state.thought !== null && !cumulative.startsWith(state.reasoningParts.get(index) ?? "")) {
      finishReasoning()
    }
    if (cumulative) {
      state.reasoningParts.set(index, cleanReasoning(cumulative))
    } else {
      state.reasoningParts.set(index, (state.reasoningParts.get(index) ?? "") + delta)
    }
    const text = [...state.reasoningParts.keys()].sort((a, b) => a - b).map((key) => state.reasoningParts.get(key)).join("\n\n")
    state.phase = "thinking"
    state.detail = "reasoning"
    if (state.thought === null) {
      hideThinking()
      const at = now()
      state.thought = { text, live: true, started: state.thoughtSince || at, updated: at, expanded: true }
      processItem({ kind: "reasoning", thought: state.thought })
    } else {
      state.thought.text = text
      state.thought.updated = now()
    }
  }

  function finishReasoning() {
    const thought = state.thought
    if (thought === null) {
      return
    }
    thought.live = false
    thought.text = thought.text.trim()
    state.thoughtSince = thought.updated
    state.thought = null
    state.reasoningParts.clear()
  }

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

  function placeCard(card: UiCard) {
    const item: Item = { kind: "ui", card }
    if (state.busy && state.process !== null && !state.process.completed) {
      hideThinking()
      processItem(item)
    } else {
      mountTranscript(item)
    }
  }

  // An interface generate_ui drew: a new card, or the card with that id redrawn in place.
  function showCard(id: string, title: string, spec: Record<string, unknown>, reset: boolean, status: UiCard["status"]) {
    const existing = state.cards.get(id)
    if (existing !== undefined) {
      existing.spec = spec
      existing.title = title || existing.title
      existing.reset = reset
      existing.status = status
      existing.version++
      return existing
    }
    const card: UiCard = { id, title, spec, requestId: "", status, version: 0, reset: false }
    state.cards.set(id, card)
    placeCard(card)
    return card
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
    if (call.name === "generate_ui" && call.status !== "failed") {
      // Its card stands in the transcript instead.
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
  function stays(call: ToolCall) {
    return call.name === "spawn_agent" || call.name === "generate_image" || (call.name === "bash" && call.args.background === true)
  }

  // A finished thought as a summary row: "Thought 2.4s" with its text under it.
  function thoughtCall(thought: Thought) {
    const call = newCall(`thought-${thought.started}`, "thought")
    call.status = "done"
    call.label = `Thought ${thoughtDuration(Math.max(0, thought.updated - thought.started))}`
    call.detail = thought.text
    return call
  }

  function foldIntoSummary(process: Process, verb: string, time: string) {
    const assistants = process.items.filter((item) => item.kind === "assistant")
    const last = assistants[assistants.length - 1]
    const calls: ToolCall[] = []
    const kept: Item[] = []
    for (const item of process.items) {
      if (item.kind === "reasoning") {
        calls.push(thoughtCall(item.thought))
      } else if (item.kind === "tool" && stays(item.call)) {
        // Subagents, generated images and background jobs stay: each is still something to open.
        kept.push(item)
      } else if (item.kind === "tool") {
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
    const costs = payload.model_costs
    if (costs && typeof costs === "object") {
      const kept: Record<string, number> = {}
      for (const [name, amount] of Object.entries(costs as Record<string, unknown>)) {
        if (typeof amount === "number") {
          kept[name] = amount
        }
      }
      if (Object.keys(kept).length) {
        state.modelCosts = kept
        m.sessionCost = Object.values(kept).reduce((sum, value) => sum + value, 0)
      }
    }
  }

  // An artifact's own folder (artifacts/<id>/v<N>/<entry>), so every version of it counts once.
  function artifactKey(path: string) {
    const match = /^(.*\/artifacts\/[^/]+)\/v\d+\//.exec(path)
    return match !== null ? match[1] : path
  }

  function showArtifact(payload: Payload, updated: boolean) {
    const path = payload.path
    const title = payload.title
    if (typeof path !== "string" || typeof title !== "string") {
      return
    }
    const detail = `${String(payload.kind ?? "")} · v${String(payload.version ?? "")}${updated ? " · updated" : ""}`
    state.artifacts.set(artifactKey(path), { title, detail, path, id: String(payload.id ?? "") })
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
      finishReasoning()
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
      finishReasoning()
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
      finishReasoning()
      state.phase = "idle"
      state.detail = "cancelled"
      setThinking("Cancelled")
      const reason = String(payload.reason ?? "Cancelled").replace(/_/g, " ")
      showBanner(reason.slice(0, 1).toUpperCase() + reason.slice(1), "esc already pressed")
      finishProcess("Cancelled", false)
    },
    run_limit_exceeded(payload) {
      finishReasoning()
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
      // A thought's clock starts with the model turn, or where the previous thought ended.
      state.thoughtSince = now()
      setChurning()
    },
    turn_completed(payload) {
      finishReasoning()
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
    // An approval or question the run decided by itself (unattended, or a rule).
    auto_decision(payload) {
      const field = (key: string) => (typeof payload[key] === "string" ? String(payload[key]).trim() : "")
      if (field("kind") === "ask_user") {
        const question = field("question")
        addNotice(["auto-skipped question", "unattended", question.length > 60 ? `${question.slice(0, 59)}…` : question].filter(Boolean).join(" · "))
        return
      }
      const tool = field("tool") || "tool"
      const rule = field("rule")
      const decision = field("decision")
      addNotice(decision === "allow" ? `auto-approved ${tool}${rule ? ` · ${rule}` : ""}` : decision === "deny" ? `auto-denied ${tool}${rule ? ` · rule ${rule}` : ""}` : `auto decision · ${tool}`)
    },
    artifact_created(payload) {
      showArtifact(payload, false)
    },
    artifact_updated(payload) {
      showArtifact(payload, true)
    },
    artifact_deleted(payload) {
      const id = payload.id
      if (typeof id !== "string") {
        return
      }
      for (const [key, artifact] of state.artifacts) {
        if (artifact.id === id || key.endsWith(`/${id}`)) {
          state.artifacts.delete(key)
        }
      }
      addNotice(`Artifact deleted · ${id}`)
    },
    reasoning_delta(payload) {
      addReasoning(payload)
    },
    text_delta(payload) {
      const delta = String(payload.delta ?? "")
      if (!delta) {
        return
      }
      finishReasoning()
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
      finishReasoning()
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
      finishReasoning()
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
        // A waiting generate_ui interface: the card takes the answer, not the composer.
        const id = String(payload.ui_id ?? `call-${String(payload.tool_call_id ?? "")}`)
        const card = state.cards.get(id) ?? showCard(id, String(payload.ui_title ?? payload.question ?? ""), payload.ui_spec as Record<string, unknown>, false, "waiting")
        card.requestId = String(payload.request_id ?? "")
        card.status = "waiting"
        state.focusCard = card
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
      }
    },
    ui_shown(payload) {
      if (payload.spec && typeof payload.spec === "object") {
        showCard(String(payload.id ?? ""), String(payload.title ?? ""), payload.spec as Record<string, unknown>, payload.reset === true, payload.wait === true ? "waiting" : "live")
      }
    },
    ui_removed(payload) {
      const card = state.cards.get(String(payload.id ?? ""))
      if (card !== undefined) {
        card.status = "done"
      }
    },
  }

  // The subagent a spawn_agent call started: by its call id, or by its prompt and label.
  function subagentOf(call: ToolCall) {
    for (const sub of state.subagents.values()) {
      if (sub.toolCallId === call.id) {
        return sub
      }
    }
    for (const sub of state.subagents.values()) {
      if (!sub.toolCallId && sub.prompt && sub.prompt === String(call.args.prompt ?? "")) {
        return sub
      }
    }
    return null
  }

  function subagentFor(id: string, parentId: string): Subagent {
    let found = state.subagents.get(id)
    if (found === undefined) {
      const child = createState(state.subagents)
      found = {
        id, parentId, label: "subagent", prompt: "", status: "running", modelId: "", toolCallId: "", sessionId: id,
        outputText: "",
        view: {
          handle: child.handle,
          addUser: (text: string) => {
            child.addUser(text)
          },
          settle: child.settle,
          state: child.state,
        },
      }
      state.subagents.set(id, found)
    }
    return found
  }

  // agent_spawned: the child's record, and its prompt as the first message of its transcript.
  function spawned(payload: Payload) {
    const id = String(payload.child_id ?? "")
    if (!id) {
      return
    }
    const sub = subagentFor(id, String(payload.agent_id ?? ""))
    const fresh = !sub.prompt
    sub.label = String(payload.label ?? sub.label) || sub.label
    sub.prompt = String(payload.prompt ?? sub.prompt)
    sub.modelId = String(payload.model_id ?? sub.modelId)
    sub.toolCallId = String(payload.parent_call_id ?? payload.tool_call_id ?? sub.toolCallId)
    sub.sessionId = String(payload.child_session_id ?? id)
    if (fresh) {
      sub.view.addUser(sub.prompt || "Child task")
    }
  }

  function childFinished(event: string, payload: Payload) {
    const sub = state.subagents.get(String(payload.child_id ?? ""))
    if (sub === undefined) {
      return
    }
    sub.status = event === "agent_completed" ? "completed" : payload.error_type === "HarnessCancelled" ? "cancelled" : "failed"
    sub.outputText = String(payload.output_text ?? payload.message ?? sub.outputText)
    sub.view.settle(sub.status, sub.outputText)
    if (state.questionAgent === sub.id && state.question !== null) {
      state.question = null
      state.questionAgent = ""
    }
    if (sub.parentId === "" || !state.subagents.has(sub.parentId)) {
      addNotice(`Subagent ${sub.label} ${sub.status} · Ctrl+G to inspect`)
    }
  }

  // An event of a subagent: its status here, the rest to its own transcript. Its questions and
  // approvals are the user's to answer, so they show in this composer, as Textual's do.
  function childEvent(event: string, payload: Payload) {
    const id = String(payload.agent_id ?? "")
    if (!id) {
      return
    }
    const sub = subagentFor(id, String(payload.parent_id ?? ""))
    if (event === "run_started") {
      sub.status = "running"
      sub.modelId = String(payload.model_id ?? sub.modelId)
    } else if (event === "run_completed") {
      sub.status = "completed"
      sub.outputText = String(payload.output_text ?? sub.outputText)
    } else if (["run_failed", "run_cancelled", "run_limit_exceeded"].includes(event)) {
      sub.status = event === "run_cancelled" || payload.error_type === "HarnessCancelled" ? "cancelled" : "failed"
    }
    if (event === "question_asked") {
      handlers.question_asked(payload)
      state.questionAgent = id
      sub.view.handle("notice", { text: "Waiting for an answer in the parent session." })
      return
    }
    const own: Payload = { ...payload }
    delete own.parent_id
    sub.view.handle(event, own)
  }

  // The children a resumed session saved, with their events, as the server reads them back.
  function restoreSubagents(children: Payload[]) {
    for (const child of children) {
      const id = String(child.child_id ?? "")
      if (!id || state.subagents.has(id)) {
        continue
      }
      spawned(child)
      const sub = state.subagents.get(id)!
      for (const pair of (child.events ?? []) as [string, Payload][]) {
        const [event, payload] = pair
        if (event === "agent_spawned" || event === "agent_completed" || event === "agent_failed") {
          continue
        }
        const own: Payload = { ...payload }
        delete own.parent_id
        sub.view.handle(event, own)
      }
      sub.status = String(child.status ?? sub.status)
      sub.outputText = String(child.output_text ?? "") || sub.outputText
      sub.view.settle(sub.status, sub.outputText)
    }
    changed()
  }

  // A child's transcript once it stops: its last text as the reply, and the run closed.
  function settle(status: string, output: string) {
    if (status === "running") {
      return
    }
    finishReasoning()
    if (state.assistant === null && output && state.process !== null && !state.process.completed) {
      setAssistant(output, true)
    }
    finishAssistant()
    finishProcess(`Child ${status}`, false)
    state.busy = false
    state.phase = "idle"
    changed()
  }

  function addUser(text: string) {
    state.process = null
    state.assistant = null
    mountTranscript({ kind: "user", text })
    changed()
  }

  function handle(event: string, payload: Payload) {
    if (event === "agent_spawned") {
      spawned(payload)
    } else if (event === "agent_completed" || event === "agent_failed") {
      childFinished(event, payload)
    } else if (payload.parent_id) {
      childEvent(event, payload)
      changed()
      return
    }
    if (event === "notice") {
      addNotice(String(payload.text ?? ""))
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

  // A generate_ui call from resumed history, drawn as it ended: a one-off or waiting card is done;
  // a card kept by id stays live, so its actions still reach the agent.
  function replayCard(call: ToolCall) {
    const args = call.args
    const id = typeof args.id === "string" && args.id ? args.id : `call-${call.id}`
    if (args.remove === true) {
      const card = state.cards.get(id)
      if (card !== undefined) {
        card.status = "done"
      }
      return
    }
    const ui = call.record?.ui
    if (!ui || typeof ui !== "object") {
      return
    }
    let spec = ui as Record<string, unknown>
    if (call.result.startsWith("{")) {
      // A waiting card shows what the user left in it: the state its answer carried back.
      try {
        const answer = JSON.parse(call.result) as { state?: unknown }
        if (answer.state && typeof answer.state === "object") {
          spec = { ...spec, state: answer.state }
        }
      } catch {
        // An answer typed as text leaves the card as the model drew it.
      }
    }
    const kept = typeof args.id === "string" && args.id !== "" && args.wait !== true
    showCard(id, String(args.title ?? ""), spec, args.reset === true, kept ? "live" : "done")
  }

  // A prompt the user just sent: the row, and a fresh run state.
  function startTurn(text: string, images: ImageChip[] = [], pasted: string[] = []) {
    state.assistant = null
    state.process = null
    state.tools.clear()
    state.openGroup = null
    mountTranscript({ kind: "user", text, images, pasted })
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
        ((item.entries ?? []) as Payload[]).flatMap((entry) => {
          if (entry.kind === "call") return [callFromHistory(entry)]
          if (entry.kind !== "thought") return []
          const call = newCall(`thought-${Math.random()}`, "thought")
          call.status = "done"
          call.label = String(entry.title ?? "Thought")
          call.detail = String(entry.content ?? "")
          return [call]
        })
      if (kind === "user") {
        const images = ((item.images ?? []) as Payload[]).map((image): ImageChip => ({
          number: String(image.number ?? ""), filename: String(image.filename ?? ""), mediaType: String(image.media_type ?? ""),
          path: "", summary: String(image.summary ?? ""),
        }))
        mountTranscript({ kind: "user", text: String(item.text ?? ""), images })
      } else if (kind === "assistant") {
        mountTranscript({ kind: "assistant", text: String(item.text ?? ""), streaming: false })
      } else if (kind === "group") {
        mountTranscript({ kind: "group", calls: calls(), expanded: false })
      } else if (kind === "summary") {
        const folded = calls()
        const shown = (call: ToolCall) => call.name === "generate_ui" && call.status !== "failed"
        // A folded run keeps its interfaces above the fold, as a live run leaves them.
        folded.filter(shown).forEach(replayCard)
        mountTranscript({ kind: "summary", verb: String(item.verb ?? ""), duration: String(item.duration ?? ""), calls: folded.filter((call) => !shown(call)), expanded: false })
      } else if (kind === "tool") {
        const call = callFromHistory({ record: item.record, verb: item.verb, reason: item.reason })
        state.tools.set(call.id, call)
        if (call.name === "generate_ui" && call.status !== "failed") {
          replayCard(call)
        } else {
          mountTranscript({ kind: "tool", call })
        }
      } else if (kind === "notice") {
        mountTranscript({ kind: "notice", text: String(item.text ?? ""), tone: (String(item.tone ?? "info") as Tone) })
      }
    }
    state.entries.push(...meanwhile)
    mountTranscript({ kind: "notice", text: `Resumed session · ${sessionId}`, tone: "info" })
    changed()
  }

  // An empty transcript and run state, for a cleared screen or another session.
  function reset() {
    state.entries = []
    state.process = null
    state.assistant = null
    state.openGroup = null
    state.tools.clear()
    state.question = null
    state.streamText = ""
    state.assistantOpen = false
    state.cards.clear()
    state.thought = null
    state.reasoningParts.clear()
    state.focusCard = null
    changed()
  }

  function endTurn() {
    state.busy = false
    changed()
  }

  return { addNotice, addUser, changed, subagentOf, endTurn, handle, loadHistory, reset, restoreSubagents, settle, showBanner, startTurn, state }
}

type AppState = ReturnType<typeof createState>

export { compactTokens, createState, duration, EXPLORE_TOOLS, grouped, recordOf, thoughtDuration }
export type { AppState, Entry, ImageChip, Item, Metrics, Phase, Process, Question, Subagent, Thinking, Thought, ToolCall }
