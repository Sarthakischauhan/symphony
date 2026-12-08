// Symphony's terminal client. `symphony` starts the local server and runs
// this with SYMPHONY_SERVER_URL and SYMPHONY_SERVER_TOKEN; `symphony attach`
// runs it against a server already up. Everything on screen is drawn from
// the session's event stream.

import { type Key, matchesShortcut, runApp, Textarea, text } from "tui"

import { createClient, type Payload } from "./api.ts"
import { colors } from "./palette.ts"
import { createState } from "./state.ts"
import { draw, type Recent, type ViewModel } from "./view.ts"

const origin = process.env.SYMPHONY_SERVER_URL ?? ""
const token = process.env.SYMPHONY_SERVER_TOKEN ?? ""
if (!origin || !token) {
  process.stderr.write("symphony-tui: run it through `symphony` or `symphony attach URL`; no server was given.\n")
  process.exit(2)
}

const client = createClient(origin, token)
const presenter = createState()
const { state } = presenter
const queue: string[] = []
let draft = ""
let workspace = ""
let scroll = 0
let escapeUntil = 0
let maxScroll = 0
let pageRows = 10
let menuChoices = 0
let lastInput = 0

// Python's date.toordinal(), so the first tip matches the Textual card's.
const today = new Date()
let tipIndex = Math.floor(Date.UTC(today.getFullYear(), today.getMonth(), today.getDate()) / 86_400_000) + 719_163

const model: ViewModel = {
  state,
  workspace,
  welcome: null,
  recent: [],
  tipIndex,
  scroll: 0,
  composerRows: 1,
  now: 0,
}

function now() {
  return performance.now() / 1000
}

function relativeTime(value: string) {
  const updated = Date.parse(value)
  if (Number.isNaN(updated)) {
    return value
  }
  const seconds = Math.max(0, Math.floor((Date.now() - updated) / 1000))
  if (seconds < 60) {
    return "just now"
  }
  if (seconds < 3_600) {
    return `${Math.floor(seconds / 60)}m ago`
  }
  if (seconds < 86_400) {
    return `${Math.floor(seconds / 3_600)}h ago`
  }
  return `${Math.floor(seconds / 86_400)}d ago`
}

function displayPath(path: string) {
  const home = process.env.HOME ?? ""
  if (home && path === home) {
    return "~"
  }
  if (home && path.startsWith(`${home}/`)) {
    return `~/${path.slice(home.length + 1)}`
  }
  return path
}

const app = runApp({
  view(frame) {
    model.now = now()
    model.scroll = scroll
    model.workspace = workspace
    model.tipIndex = tipIndex
    const columns = Math.max(1, frame.rect.columns - 12)
    Textarea.Root(
      frame,
      {
        id: "prompt",
        label: "Prompt",
        value: draft,
        placeholder: "Ask Symphony...",
        // The placeholder keeps the theme's muted color; typed text is the foreground.
        style: draft ? { fg: colors.foreground, bg: colors.background } : { bg: colors.background },
        onValueChange: (value) => {
          draft = value
          lastInput = now()
        },
        onSubmit: (value) => {
          submit(value)
          frame.redraw()
        },
      },
      (root) => {
        model.composerRows = Math.max(1, Math.min(10, root.api.rows(columns)))
        const layout = draw(frame, model)
        maxScroll = layout.maxScroll
        pageRows = Math.max(1, layout.transcriptHeight - 1)
        menuChoices = layout.menu?.choices ?? 0
        Textarea.Field(root, layout.field)
        // Textual draws its cursor as a reversed cell; on an empty prompt that is the placeholder's first letter.
        // It blinks every half second, and shows again on each key, as Textual's does.
        const blinkOn = Math.floor((now() - lastInput) / 0.5) % 2 === 0
        if (!draft && frame.cursor) {
          if (blinkOn) {
            text(frame, frame.cursor.x, frame.cursor.y, "A", { fg: colors.background, bg: colors.foreground })
          }
          frame.cursor = null
        }
      },
    )
  },
  keys: (key, frame) => onKey(key, frame.redraw),
  theme: {
    primary: { fg: colors.accent, bold: true },
    success: { fg: colors.string, bold: true },
    destructive: { fg: colors.keyword, bold: true },
    muted: { fg: colors.muted, bg: colors.background },
    highlight: { bg: colors.overlay },
    selected: { bold: true },
    code: { fg: colors.tag },
    link: { fg: colors.function, underline: true },
    heading: { bold: true },
    border: { fg: colors.edge },
    match: { fg: colors.background, bg: colors.type },
    disabled: { fg: colors.mutedDim },
    hover: { underline: true },
    active: { fg: colors.accent, bold: true },
    warning: { fg: colors.number, bold: true },
    info: { fg: colors.function },
    selection: { bg: colors.overlay },
    focusBorder: { fg: colors.panelEdgeFocus },
  },
})

function onKey(key: Key, redraw: () => void) {
  lastInput = now()
  if (matchesShortcut(key, "ctrl+c") || matchesShortcut(key, "ctrl+q") || matchesShortcut(key, "ctrl+d")) {
    quit()
    return true
  }
  const question = state.question
  if (question !== null && menuChoices > 0) {
    if (matchesShortcut(key, "up")) {
      question.selected = (question.selected - 1 + menuChoices) % menuChoices
      redraw()
      return true
    }
    if (matchesShortcut(key, "down")) {
      question.selected = (question.selected + 1) % menuChoices
      redraw()
      return true
    }
  }
  if (matchesShortcut(key, "escape") || matchesShortcut(key, "ctrl+x")) {
    if (question !== null && question.kind === "approval") {
      void answer(question.choices.includes("Deny") ? "Deny" : "")
      return true
    }
    if (!state.busy) {
      state.question = null
      return true
    }
    if (matchesShortcut(key, "escape") && now() > escapeUntil) {
      escapeUntil = now() + 3
      presenter.showBanner("Press Esc again to cancel the run", "Esc again within 3 seconds")
      redraw()
      return true
    }
    escapeUntil = 0
    cancelRun()
    redraw()
    return true
  }
  if (matchesShortcut(key, "pageup")) {
    scroll = Math.min(maxScroll, scroll + pageRows)
    redraw()
    return true
  }
  if (matchesShortcut(key, "pagedown")) {
    scroll = Math.max(0, scroll - pageRows)
    redraw()
    return true
  }
  if (matchesShortcut(key, "ctrl+l")) {
    clearTranscript()
    redraw()
    return true
  }
  return false
}

function quit() {
  if (client.running) {
    void client.interrupt().catch(() => {})
  }
  app.stop()
  process.exit(0)
}

function cancelRun() {
  state.question = null
  presenter.showBanner("Cancelling…", "esc already pressed")
  void client.interrupt().catch((error: Error) => presenter.addNotice(error.message, "error"))
}

function clearTranscript() {
  state.entries = []
  state.process = null
  state.assistant = null
  presenter.changed()
}

async function answer(value: string) {
  const question = state.question
  if (question === null) {
    return
  }
  state.question = null
  state.phase = "thinking"
  try {
    const landed = await client.answer(question.requestId, value)
    if (!landed) {
      presenter.addNotice("The server had nothing waiting for that.", "warning")
    }
  } catch (error) {
    presenter.addNotice((error as Error).message, "error")
  }
  app.redraw()
}

function submit(value: string) {
  const textValue = value.trim()
  draft = ""
  const question = state.question
  if (question !== null) {
    if (question.kind === "approval" || (!textValue && question.choices.length)) {
      void answer(question.choices[question.selected] ?? "")
    } else {
      void answer(textValue)
    }
    if (textValue && question.kind === "approval") {
      queue.push(textValue)
    }
    return
  }
  if (!textValue) {
    return
  }
  if (textValue === "/quit" || textValue === "/exit") {
    quit()
    return
  }
  if (textValue === "/clear") {
    clearTranscript()
    return
  }
  if (state.busy) {
    queue.push(textValue)
    presenter.addNotice(`Queued · ${textValue}`)
    return
  }
  void runTurn(textValue)
}

async function runTurn(message: string) {
  scroll = 0
  presenter.startTurn(message)
  app.redraw()
  try {
    const done = await client.run(message)
    if (done.status === "failed" && state.detail !== "failed") {
      presenter.showBanner(String(done.error ?? "The run failed."))
    }
  } catch (error) {
    presenter.showBanner((error as Error).message)
  }
  presenter.endTurn()
  if (state.phase !== "idle") {
    state.phase = "idle"
  }
  app.redraw()
  const next = queue.shift()
  if (next !== undefined) {
    void runTurn(next)
  }
}

// Animate the live status (the churning clock, the shimmer) while a run is in flight.
setInterval(() => {
  if (state.busy || (state.banner !== null && state.banner.until > now() - 1)) {
    app.redraw()
  }
}, 120)
// Blink the composer's cursor.
setInterval(() => {
  if (!draft) {
    app.redraw()
  }
}, 500)
setInterval(() => {
  tipIndex++
  if (state.entries.length === 0) {
    app.redraw()
  }
}, 12_000)

async function follow() {
  for (;;) {
    try {
      await client.follow((event: string, payload: Payload) => {
        presenter.handle(event, payload)
        app.redraw()
      })
    } catch (error) {
      presenter.addNotice(`Disconnected · ${(error as Error).message}`, "error")
      app.redraw()
      return
    }
    await new Promise((resolve) => setTimeout(resolve, 250))
  }
}

async function start() {
  try {
    const info = await client.info()
    workspace = displayPath(info.path)
    const opened = await client.open(process.env.SYMPHONY_TUI_MODEL || undefined, process.env.SYMPHONY_TUI_SESSION || undefined)
    state.model = opened.model
    const [welcome, sessions] = await Promise.all([client.welcome(), client.sessions().catch(() => [])])
    model.welcome = welcome
    state.metrics.contextLimit = typeof welcome.context_limit === "number" ? welcome.context_limit : null
    const recent: Recent[] = []
    for (const item of sessions as Payload[]) {
      if (item.active || item.session_id === opened.sessionId) {
        continue
      }
      recent.push({ title: String(item.first_message ?? ""), age: relativeTime(String(item.updated_at ?? "")) })
      if (recent.length >= 5) {
        break
      }
    }
    model.recent = recent
  } catch (error) {
    presenter.addNotice(`Offline · ${(error as Error).message}`, "error")
  }
  app.redraw()
  void follow()
}

void start()
