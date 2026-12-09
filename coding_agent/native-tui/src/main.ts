// Symphony's terminal client. `symphony` starts the local server and runs
// this with SYMPHONY_SERVER_URL and SYMPHONY_SERVER_TOKEN; `symphony attach`
// runs it against a server already up. Everything on screen is drawn from
// the session's event stream and the server's terminal routes.

import { type Frame, type Key, matchesShortcut, runApp, Textarea, text } from "tui"

import { type Catalog, createClient, type Payload } from "./api.ts"
import { activeMention, completeMention, type FileMatch, type Menu, menuFor, moveSelection, questionMenu } from "./menu.ts"
import { colors } from "./palette.ts"
import { createState, recordOf, type ToolCall } from "./state.ts"
import { draw, type Hit, type Recent, type ViewModel } from "./view.ts"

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
let lastInput = 0
let hits: Hit[] = []
let catalog: Catalog | null = null
let files: FileMatch[] | null = null
let filesQuery: string | null = null
let filesStale = true
let menu: Menu | null = null
let checked = new Set<string>()
let setPrompt: ((value: string) => void) | null = null
let columns = 100
let reloadQueued = false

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
  menu: null,
  queued: queue,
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

// --- the menu above the composer ----------------------------------------------------

function refreshMenu() {
  const question = state.question
  let next: Menu | null = null
  if (question !== null && question.kind !== "approval") {
    next = questionMenu(question, checked)
  } else if (question === null) {
    const mention = activeMention(draft)
    if (mention !== null && mention.query !== filesQuery) {
      const query = mention.query
      filesQuery = query
      const refresh = filesStale
      filesStale = false
      void client
        .files(query, refresh)
        .then((found) => {
          if (filesQuery === query) {
            files = found
            refreshMenu()
            app.redraw()
          }
        })
        .catch(() => {})
    }
    next = menuFor(draft, catalog, mention !== null ? files : null)
  }
  // Keep the highlight when the same list is shown again.
  if (next !== null && menu !== null && next.kind === menu.kind && next.values.join("\n") === menu.values.join("\n")) {
    next.selected = menu.selected
    next.offset = menu.offset
  }
  menu = next
  model.menu = next
}

function closeMenu() {
  menu = null
  model.menu = null
}

function chooseMenu(submit: boolean) {
  const current = menu
  if (current === null || !current.values.length) {
    return false
  }
  const value = current.values[current.selected] ?? ""
  if (current.kind === "question") {
    void answer(value)
    return true
  }
  if (current.kind === "files") {
    files = null
    filesQuery = null
    prompt(completeMention(draft, value.replace(/^@/, "")))
    return true
  }
  if (submit) {
    closeMenu()
    submitPrompt(value)
    return true
  }
  prompt(value)
  return true
}

function prompt(value: string) {
  draft = value
  setPrompt?.(value)
  refreshMenu()
}

// Keys the composer sees before its text field: the menus, and Ctrl+Enter.
function composerKeys(key: Key) {
  lastInput = now()
  if (matchesShortcut(key, "ctrl+enter")) {
    submitPrompt(draft)
    return true
  }
  const question = state.question
  const up = matchesShortcut(key, "up")
  const down = matchesShortcut(key, "down")
  if (question !== null && question.kind === "approval") {
    if (up || down) {
      const count = question.choices.length
      question.selected = (question.selected + (up ? -1 : 1) + count) % count
      return true
    }
    return false
  }
  const current = menu
  if (current === null) {
    return false
  }
  if (current.kind === "question" && question !== null) {
    if (question.multi && matchesShortcut(key, "space") && !draft) {
      const choice = current.values[current.selected] ?? ""
      if (checked.has(choice)) {
        checked.delete(choice)
      } else if (choice) {
        checked.add(choice)
      }
      refreshMenu()
      return true
    }
    if (matchesShortcut(key, "enter")) {
      if (draft.trim()) {
        return false
      }
      if (question.multi) {
        const picked = question.choices.filter((choice) => checked.has(choice))
        if (picked.length) {
          void answer(JSON.stringify(picked))
        }
        return true
      }
      if (!current.values.length) {
        void answer(question.fallback)
        return true
      }
    }
  }
  if (up || down) {
    moveSelection(current, up ? -1 : 1)
    if (current.kind === "question" && question !== null) {
      question.selected = current.selected
    }
    return true
  }
  if (matchesShortcut(key, "tab")) {
    return chooseMenu(false)
  }
  if (matchesShortcut(key, "enter")) {
    return chooseMenu(true)
  }
  return false
}

// --- the app ------------------------------------------------------------------------

const app = runApp({
  view(frame) {
    model.now = now()
    model.scroll = scroll
    model.workspace = workspace
    model.tipIndex = tipIndex
    columns = Math.max(1, frame.rect.columns - 12)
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
          refreshMenu()
        },
        onSubmit: (value) => {
          submitPrompt(value)
          frame.redraw()
        },
      },
      (root) => {
        setPrompt = (value) => root.api.setValue(value)
        model.composerRows = Math.max(1, Math.min(10, root.api.rows(columns)))
        const layout = draw(frame, model)
        maxScroll = layout.maxScroll
        pageRows = Math.max(1, layout.transcriptHeight - 1)
        hits = layout.hits
        Textarea.Field(root, layout.field)
        // The composer takes keys first, Tab included, as the Textual composer does.
        for (const item of frame.focusables) {
          if (item.root === "prompt") {
            const edit = item.keys
            item.keys = (key) => composerKeys(key) || edit(key)
            item.acceptsTab = true
          }
        }
        // Textual draws its cursor as a reversed cell; on an empty prompt that is the placeholder's
        // first letter. It blinks every half second, and shows again on each key.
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
  keys: (key, frame) => onKey(key, frame),
  mouse: { motion: false },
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

function onKey(key: Key, frame: Frame) {
  lastInput = now()
  if (key.mouse !== undefined) {
    return onMouse(key, frame)
  }
  if (matchesShortcut(key, "ctrl+c") || matchesShortcut(key, "ctrl+q") || matchesShortcut(key, "ctrl+d")) {
    quit()
    return true
  }
  if (matchesShortcut(key, "escape") || matchesShortcut(key, "ctrl+x")) {
    const question = state.question
    if (question !== null && question.kind === "approval") {
      void answer(question.choices.includes("Deny") ? "Deny" : "")
      return true
    }
    if (menu !== null && question === null) {
      closeMenu()
      frame.redraw()
      return true
    }
    if (!state.busy) {
      return true
    }
    if (matchesShortcut(key, "escape") && now() > escapeUntil) {
      escapeUntil = now() + 3
      presenter.showBanner("Press Esc again to cancel the run", "Esc again within 3 seconds")
      frame.redraw()
      return true
    }
    escapeUntil = 0
    cancelRun()
    frame.redraw()
    return true
  }
  if (matchesShortcut(key, "pageup")) {
    scroll = Math.min(maxScroll, scroll + pageRows)
    frame.redraw()
    return true
  }
  if (matchesShortcut(key, "pagedown")) {
    scroll = Math.max(0, scroll - pageRows)
    frame.redraw()
    return true
  }
  if (matchesShortcut(key, "ctrl+l")) {
    clearTranscript()
    frame.redraw()
    return true
  }
  if (matchesShortcut(key, "ctrl+b")) {
    void runCommand("dashboard", "")
    return true
  }
  return false
}

function onMouse(key: Key, frame: Frame) {
  const mouse = key.mouse!
  const hit = hits.find((item) => item.y === mouse.y && mouse.x >= item.x && mouse.x < item.x + item.columns)
  if (mouse.action === "scroll-up" || mouse.action === "scroll-down") {
    const step = mouse.action === "scroll-up" ? -1 : 1
    if (hit !== undefined && hit.kind === "menu" && menu !== null) {
      // The wheel moves the highlight and stops at the ends.
      menu.selected = Math.max(0, Math.min(menu.choices.length - 1, menu.selected + step))
    } else {
      scroll = Math.max(0, Math.min(maxScroll, scroll - step * 3))
    }
    frame.redraw()
    return true
  }
  if (mouse.action !== "press" || mouse.button !== "left" || hit === undefined) {
    return false
  }
  if (hit.kind === "approval" && state.question !== null) {
    state.question.selected = hit.choice
    void answer(state.question.choices[hit.choice] ?? "")
  } else if (hit.kind === "menu" && menu !== null) {
    menu.selected = hit.choice
    chooseMenu(menu.kind !== "files")
  } else if (hit.kind === "send-now") {
    sendQueuedNow()
  } else if (hit.kind === "edit-queued") {
    editQueued()
  } else if (hit.kind === "transcript" && hit.click !== undefined) {
    const click = hit.click
    if (click.kind === "fold") {
      click.item.expanded = !click.item.expanded
      presenter.changed()
    } else if (click.kind === "tool") {
      void toggleCard(click.call)
    } else {
      const session = model.recent[click.index]
      if (session !== undefined) {
        void runCommand("resume", session.id)
      }
    }
  }
  frame.redraw()
  return true
}

// Open or close a finished card in place; its body is the Textual card's, rendered by the server.
async function toggleCard(call: ToolCall) {
  if (call.status === "preparing" || call.status === "running") {
    return
  }
  call.expanded = !call.expanded
  if (call.expanded && call.body === null) {
    try {
      call.body = (await client.tool(recordOf(call), Math.max(1, columns + 3))).card
    } catch (error) {
      call.expanded = false
      presenter.addNotice((error as Error).message, "error")
    }
  }
  presenter.changed()
  app.redraw()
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
  closeMenu()
  presenter.showBanner("Cancelling…", "esc already pressed")
  void client.interrupt().catch((error: Error) => presenter.addNotice(error.message, "error"))
}

function clearTranscript() {
  presenter.reset()
  scroll = 0
}

async function answer(value: string) {
  const question = state.question
  if (question === null) {
    return
  }
  state.question = null
  checked = new Set()
  closeMenu()
  state.phase = "thinking"
  try {
    const landed = await client.answer(question.requestId, value)
    if (!landed) {
      presenter.addNotice("The server had nothing waiting for that.", "warning")
    }
  } catch (error) {
    presenter.addNotice((error as Error).message, "error")
  }
  refreshMenu()
  app.redraw()
}

// --- prompts and the queue ------------------------------------------------------------

function submitPrompt(value: string) {
  const textValue = value.trim()
  const question = state.question
  prompt("")
  if (question !== null) {
    if (question.kind === "approval") {
      void answer(question.choices[question.selected] ?? "")
      if (textValue) {
        queue.push(textValue)
      }
    } else {
      void answer(textValue || question.fallback)
    }
    return
  }
  if (!textValue) {
    return
  }
  if (textValue.startsWith("/")) {
    const space = textValue.search(/\s/)
    const name = (space < 0 ? textValue.slice(1) : textValue.slice(1, space)).toLowerCase()
    const argument = space < 0 ? "" : textValue.slice(space + 1).trim()
    void runCommand(name, argument)
    return
  }
  if (state.busy) {
    // A follow-up can be written while the agent works; it goes after the run, first in, first out.
    queue.push(textValue)
    return
  }
  void runTurn(textValue)
}

function sendQueuedNow() {
  if (!queue.length) {
    return
  }
  if (!state.busy) {
    void runTurn(queue.shift()!)
    return
  }
  // Steering a run in progress needs a server route; until then it waits for the run to end.
  presenter.addNotice("Message remains queued until the current run finishes.")
}

function editQueued() {
  if (!queue.length) {
    return
  }
  if (draft) {
    presenter.addNotice("Clear the composer before editing a queued message.")
    return
  }
  prompt(queue.shift()!)
}

async function runTurn(message: string) {
  scroll = 0
  presenter.startTurn(message)
  app.redraw()
  try {
    const done = await client.run(message)
    if (done.status === "failed" && state.detail !== "failed" && done.error !== "Session changed") {
      presenter.showBanner(String(done.error ?? "The run failed."))
    }
  } catch (error) {
    presenter.showBanner((error as Error).message)
  }
  presenter.endTurn()
  if (state.phase !== "idle") {
    state.phase = "idle"
  }
  // A run can change the tree, so the next `@` walks it again.
  filesStale = true
  filesQuery = null
  app.redraw()
  if (reloadQueued) {
    reloadQueued = false
    await runCommand("reload", "")
  }
  const next = queue.shift()
  if (next !== undefined) {
    void runTurn(next)
  }
}

// --- slash commands -------------------------------------------------------------------

// Commands the Textual interface refuses while a turn runs.
const NOT_WHILE_BUSY = new Set(["new", "fork", "resume", "model", "personality", "effort", "compact", "addon", "login", "theme"])

async function runCommand(name: string, argument: string) {
  if (name === "quit" || name === "exit") {
    quit()
    return
  }
  if (name === "clear") {
    clearTranscript()
    app.redraw()
    return
  }
  if (state.busy && name === "reload") {
    reloadQueued = true
    presenter.addNotice("Reload queued · it applies when the current run ends.")
    app.redraw()
    return
  }
  if (state.busy && NOT_WHILE_BUSY.has(name)) {
    presenter.addNotice(`/${name} is unavailable while a turn is running.`, "warning")
    app.redraw()
    return
  }
  let effects: Payload[]
  try {
    effects = await client.command(name, argument, Math.max(1, columns), state.metrics as unknown as Payload)
  } catch (error) {
    presenter.addNotice((error as Error).message, "error")
    app.redraw()
    return
  }
  // A new session's saved history loads once the command's other effects are on screen, as in Textual.
  let history = ""
  for (const effect of effects) {
    if (effect.type === "session") {
      await switchSession(String(effect.session_id))
      applyChrome(effect)
      history = effect.history ? String(effect.session_id) : ""
    } else {
      await applyEffect(effect)
    }
  }
  if (history) {
    await loadHistory(history)
  }
  app.redraw()
}

async function applyEffect(effect: Payload) {
  const type = String(effect.type ?? "")
  if (type === "notice") {
    const tone = String(effect.tone ?? "info")
    presenter.addNotice(String(effect.text ?? ""), tone === "error" || tone === "warning" ? tone : "info")
  } else if (type === "update") {
    presenter.showBanner(String(effect.text ?? ""))
  } else if (type === "picker") {
    prompt(`/${String(effect.picker)} `)
  } else if (type === "chrome") {
    applyChrome(effect)
    await refreshCatalog()
  } else if (type === "prompt") {
    void runTurn(String(effect.text ?? ""))
  } else if (type === "screen") {
    presenter.addNotice(`/${String(effect.screen)} is not drawn by the native client yet.`, "warning")
  }
}

function applyChrome(effect: Payload) {
  if (typeof effect.model === "string" && effect.model) {
    state.model = effect.model
  }
  if (typeof effect.context_limit === "number") {
    state.metrics.contextLimit = effect.context_limit
  }
  if (typeof effect.cost === "number") {
    state.metrics.sessionCost = effect.cost
  }
}

async function refreshCatalog() {
  try {
    catalog = await client.catalog()
  } catch {
    catalog = null
  }
  refreshMenu()
}

// Follow another session from its current end.
async function switchSession(id: string) {
  const previous = client.sessionId
  await client.useSession(id)
  presenter.reset()
  scroll = 0
  queue.length = 0
  if (previous && previous !== id) {
    void client.close(previous).catch(() => {})
  }
  await refreshCatalog()
  await refreshRecent()
}

async function loadHistory(id: string) {
  try {
    const restored = await client.history()
    presenter.loadHistory(restored.items, id)
    applyChrome(restored.chrome)
  } catch (error) {
    presenter.addNotice((error as Error).message, "error")
  }
}

async function refreshRecent() {
  const sessions = (await client.sessions().catch(() => [])) as Payload[]
  const recent: Recent[] = []
  for (const item of sessions) {
    if (item.active || item.session_id === client.sessionId) {
      continue
    }
    recent.push({ id: String(item.session_id), title: String(item.first_message ?? ""), age: relativeTime(String(item.updated_at ?? "")) })
    if (recent.length >= 5) {
      break
    }
  }
  model.recent = recent
}

// --- the event stream -------------------------------------------------------------------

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

function onEvent(event: string, payload: Payload) {
  const asking = state.question
  presenter.handle(event, payload)
  if (state.question !== asking) {
    checked = new Set()
    refreshMenu()
  }
  app.redraw()
}

async function follow() {
  for (;;) {
    const following = client.sessionId
    try {
      await client.follow(onEvent)
    } catch (error) {
      // A session switch ends the old stream; only a failure on the session in view is fatal.
      if (client.sessionId === following) {
        presenter.addNotice(`Disconnected · ${(error as Error).message}`, "error")
        app.redraw()
        return
      }
    }
    if (client.sessionId === following) {
      await new Promise((resolve) => setTimeout(resolve, 250))
    }
  }
}

async function start() {
  try {
    const info = await client.info()
    workspace = displayPath(info.path)
    const resume = process.env.SYMPHONY_TUI_SESSION || undefined
    const opened = await client.open(process.env.SYMPHONY_TUI_MODEL || undefined, resume)
    state.model = opened.model
    const welcome = await client.welcome()
    model.welcome = welcome
    state.metrics.contextLimit = typeof welcome.context_limit === "number" ? welcome.context_limit : null
    if (resume !== undefined) {
      await loadHistory(opened.sessionId)
    }
    await refreshCatalog()
    await refreshRecent()
  } catch (error) {
    presenter.addNotice(`Offline · ${(error as Error).message}`, "error")
  }
  app.redraw()
  void follow()
}

void start()
