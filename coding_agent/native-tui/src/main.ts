// Symphony's terminal client. `symphony` starts the local server and runs
// this with SYMPHONY_SERVER_URL and SYMPHONY_SERVER_TOKEN; `symphony attach`
// runs it against a server already up. Everything on screen is drawn from
// the session's event stream and the server's terminal routes.

import { writeFileSync } from "node:fs"

import { type Frame, type Key, matchesShortcut, runApp, Textarea, text } from "tui"

import { type Catalog, createClient, type Payload } from "./api.ts"
import { actionMessage, focusRow, interactive, submission, widgetKey, type Action, type Widget } from "./widgets/widget.ts"
import { activeMention, completeMention, type FileMatch, type Menu, menuFor, moveSelection, questionMenu } from "./menu.ts"
import { applyPalette, colors } from "./palette.ts"
import type { Placement, UiCard } from "./cards.ts"
import { drawScreen, type OpenScreen, screenHit, scrollKey } from "./screens.ts"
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
// The modal screen on top, if any, and the size its page was laid out for.
let open: OpenScreen | null = null
let pageSize = ""
let screenRows = 30
// The frame being drawn, for keys that move the focus, and whether it goes back to the composer.
let currentFrame: Frame | null = null
let focusPrompt = false
// json-render, loaded once the client is up (see loadGenui).
type Genui = {
  draw: (frame: Frame, placements: Placement[], onChange: () => void, onExit: (card: UiCard, outcome: unknown) => void) => void
  firstFocus: (frame: Frame, card: UiCard) => string | null
}
let genui: Genui | null = null
let genuiError = ""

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
  branch: "",
  dirty: false,
  focus: null,
  reveal: false,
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
  if (question?.widget) {
    next = null
  } else if (question !== null && question.kind !== "approval") {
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

// --- widgets in the transcript --------------------------------------------------------

function widgetsInView() {
  const found: Widget[] = []
  for (const entry of state.entries) {
    for (const item of entry.kind === "process" ? entry.items : [entry]) {
      if (item.kind === "widget" && interactive(item.widget)) found.push(item.widget)
    }
  }
  return found
}

function focusWidget(widget: Widget | null) {
  model.focus = widget
  model.reveal = widget !== null
}

// What Ctrl+O can move into, oldest first: live widgets, and show_ui cards that still take input.
type Target = { kind: "widget"; widget: Widget } | { kind: "card"; card: UiCard; id: string }

function targetsInView() {
  const found: Target[] = []
  for (const entry of state.entries) {
    for (const item of entry.kind === "process" ? entry.items : [entry]) {
      if (item.kind === "widget" && interactive(item.widget)) {
        found.push({ kind: "widget", widget: item.widget })
      } else if (item.kind === "ui" && item.card.status !== "done" && currentFrame !== null && genui !== null) {
        const focus = genui.firstFocus
        const id = focus(currentFrame, item.card)
        if (id !== null) {
          found.push({ kind: "card", card: item.card, id })
        }
      }
    }
  }
  return found
}

// The card that has the keys, if any: tui's focus is on one of its parts.
function focusedCard(targets: Target[]) {
  const focused = currentFrame?.focused ?? "prompt"
  return targets.findIndex((target) => target.kind === "card" && focused.startsWith(target.id.slice(0, target.id.indexOf(":") + 1)))
}

// Ctrl+O: into the newest widget or card, then on to older ones, then back out to the composer.
function cycleWidgets() {
  const targets = targetsInView()
  if (!targets.length) {
    presenter.showBanner("No live widgets", "An agent shows them with the widget and show_ui tools", 2)
    return
  }
  const card = focusedCard(targets)
  const at = card >= 0 ? card : model.focus === null ? -1 : targets.findIndex((target) => target.kind === "widget" && target.widget === model.focus)
  const next = at === 0 ? null : at < 0 ? targets[targets.length - 1] : targets[at - 1]
  focusWidget(next !== null && next.kind === "widget" ? next.widget : null)
  if (currentFrame !== null) {
    currentFrame.focused = next !== null && next.kind === "card" ? next.id : "prompt"
  }
  app.redraw()
}

function runAction(widget: Widget, action: Action) {
  if (widget.mode === "ask") {
    if (state.question?.widget !== widget) return
    if (action.id === "cancel") {
      widget.status = "cancelled"
      focusWidget(null)
      void answer("")
      return
    }
    const values = submission(widget)
    if (values === null) {
      model.reveal = true
      return
    }
    widget.status = "submitted"
    focusWidget(null)
    void answer(values)
    return
  }
  const values = submission(widget)
  if (values === null) {
    model.reveal = true
    return
  }
  widget.status = "sent"
  widget.sent = action.label
  sendMessage(actionMessage(widget, action, values))
}

function widgetKeys(key: Key) {
  const widget = model.focus
  if (widget === null) return false
  if (!interactive(widget)) {
    focusWidget(null)
    return false
  }
  if (matchesShortcut(key, "ctrl+c") || matchesShortcut(key, "ctrl+q") || matchesShortcut(key, "ctrl+d")) return false
  if (matchesShortcut(key, "ctrl+o")) {
    cycleWidgets()
    return true
  }
  const effect = widgetKey(widget, key)
  if (effect.kind === "blur") focusWidget(null)
  else if (effect.kind === "action") runAction(widget, effect.action)
  else model.reveal = true
  return true
}

function prompt(value: string) {
  draft = value
  setPrompt?.(value)
  refreshMenu()
}

// The terminal parser represents modified Enter as newline for CSI-u and
// modifyOtherKeys, while other input sources may report it as enter.
function isCtrlEnter(key: Key) {
  return matchesShortcut(key, "ctrl+enter") || matchesShortcut(key, "ctrl+newline")
}

// Keys the composer sees before its text field: the menus, and Ctrl+Enter.
function composerKeys(key: Key) {
  lastInput = now()
  if (open !== null) {
    return screenKey(key)
  }
  if (widgetKeys(key)) {
    return true
  }
  if (matchesShortcut(key, "ctrl+o")) {
    cycleWidgets()
    return true
  }
  if (isCtrlEnter(key)) {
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
        if (model.reveal) {
          scroll = layout.scroll
          model.reveal = false
        }
        pageRows = Math.max(1, layout.transcriptHeight - 1)
        hits = layout.hits
        Textarea.Field(root, layout.field)
        currentFrame = frame
        drawCards(frame, layout.cards)
        if (state.focusCard !== null && genuiError) {
          // Without json-render the run's wait is answered as a question, in words.
          const card = state.focusCard
          state.focusCard = null
          state.question = {
            requestId: card.requestId, question: card.title, choices: [], kind: "", tool: "show_ui",
            selected: 0, descriptions: {}, multi: false, fallback: "", widget: null,
          }
          card.requestId = ""
        }
        if (state.focusCard !== null && genui !== null) {
          const focus = genui.firstFocus
          const id = focus(frame, state.focusCard)
          if (id !== null) {
            focusWidget(null)
            frame.focused = id
            state.focusCard = null
          }
        }
        if (focusPrompt) {
          frame.focused = "prompt"
          focusPrompt = false
        }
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
        screenRows = frame.rect.rows
        if (open !== null) {
          const size = `${frame.rect.columns}x${frame.rect.rows}`
          if (open.page !== null && size !== pageSize) {
            void screenAction("")
          }
          drawScreen(frame, open)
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
  if (matchesShortcut(key, "ctrl+o") && frame.focused !== "prompt") {
    cycleWidgets()
    return true
  }
  if (matchesShortcut(key, "escape") && frame.focused !== "prompt") {
    // Esc in an interface hands the keys back to the composer; the interface stays as it is.
    frame.focused = "prompt"
    frame.redraw()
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
    void openScreen("dashboard", "")
    return true
  }
  return false
}

function onMouse(key: Key, frame: Frame) {
  const mouse = key.mouse!
  if (open !== null) {
    if (mouse.action === "scroll-up" || mouse.action === "scroll-down") {
      for (let step = 0; step < 3; step++) {
        scrollKey(open, mouse.action === "scroll-up" ? "up" : "down")
      }
      frame.redraw()
    } else if (mouse.action === "press" && mouse.button === "left") {
      const action = screenHit(open, mouse.x, mouse.y)
      if (action !== null) {
        void screenAction(action)
      }
    }
    return true
  }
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
    if (click.kind === "widget") {
      const widget = click.widget
      if (interactive(widget)) {
        model.focus = widget
        const target = click.target
        if (target !== null && target.focus >= 0) {
          focusRow(widget, target.focus)
        } else if (target !== null) {
          const x = mouse.x - (hit.left ?? hit.x) - 1
          const button = target.buttons.find((b) => x >= b.x && x < b.x + b.columns)
          if (button !== undefined) {
            focusRow(widget, widget.fields.length + button.index)
            runAction(widget, widget.actions[button.index])
          }
        }
      }
    } else if (click.kind === "fold") {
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
  if (question.widget !== null) {
    if (question.widget.status === "waiting") question.widget.status = value ? "submitted" : "cancelled"
    if (model.focus === question.widget) focusWidget(null)
  }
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

function drawCards(frame: Frame, placements: Placement[]) {
  if (placements.length || state.cards.size) {
    loadGenui()
  }
  if (genui !== null) {
    const draw = genui.draw
    draw(frame, placements, () => app.redraw(), cardExited)
    return
  }
  for (const { card, rect, clip } of placements) {
    const lines = [
      `◆ ${card.title || "Interface"}`,
      genuiError ? "This build cannot draw interfaces: json-render does not run natively here yet." : "Loading…",
      card.requestId ? "The run waits on it; answer in the composer." : "",
    ]
    lines.forEach((line, index) => {
      const y = rect.y + index
      if (line && y >= clip.top && y < clip.bottom && index < rect.rows) {
        text(frame, rect.x, y, line.slice(0, rect.columns), { fg: index ? colors.muted : colors.accent, bg: colors.background, bold: index === 0 })
      }
    })
  }
}

// A show_ui card ran its exit action: a waiting one answers the run with its result and state.
function cardExited(card: UiCard, outcome: unknown) {
  focusPrompt = true
  const requestId = card.requestId
  if (!requestId) {
    return
  }
  card.requestId = ""
  const result = (outcome ?? {}) as { result?: unknown; state?: unknown }
  state.phase = "thinking"
  void client
    .answer(requestId, JSON.stringify({ result: result.result ?? null, state: result.state ?? {} }))
    .catch((error: Error) => presenter.addNotice(error.message, "error"))
    .finally(() => app.redraw())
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

// A message from a widget: never an answer to a pending question.
function sendMessage(value: string) {
  if (state.busy || state.question !== null) {
    queue.push(value)
    return
  }
  void runTurn(value)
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
  } else if (type === "quit") {
    quit()
  } else if (type === "resume") {
    await resumePicked(String(effect.session_id), String(effect.workspace ?? ""))
  } else if (type === "command") {
    await runCommand(String(effect.command), String(effect.argument ?? ""))
  } else if (type === "palette") {
    applyPalette(effect.colors as Record<string, string>)
  } else if (type === "screen") {
    await openScreen(String(effect.screen), String(effect.argument ?? ""))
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

// --- modal screens ----------------------------------------------------------------------

async function openScreen(name: string, argument: string) {
  open = { name, argument, state: {}, page: null, offset: 0, value: "" }
  await screenAction("")
}

// The open screen's next page after `action` ("" lays the same page out again), or closing it.
async function screenAction(action: string) {
  const current = open
  if (current === null) {
    return
  }
  const columns = process.stdout.columns || 100
  const rows = process.stdout.rows || screenRows
  pageSize = `${columns}x${rows}`
  let reply: Awaited<ReturnType<typeof client.screen>>
  try {
    reply = await client.screen(current.name, current.argument, columns, rows, current.state, action)
  } catch (error) {
    open = null
    presenter.addNotice((error as Error).message, "error")
    app.redraw()
    return
  }
  if (open !== current) {
    return
  }
  if (reply.close) {
    open = null
    for (const effect of reply.effects ?? []) {
      await applyEffect(effect)
    }
  } else if (reply.page !== undefined) {
    for (const effect of reply.effects ?? []) {
      await applyEffect(effect)
    }
    const first = current.page === null
    const step = current.state.step
    current.page = reply.page
    current.state = reply.state ?? current.state
    // A new step of a wizard starts with an empty field.
    if (current.state.step !== step || reply.page.input === null) {
      current.value = ""
    }
    if (first || reply.page.scroll?.reset) {
      current.offset = reply.page.scroll?.offset ?? 0
    }
  }
  app.redraw()
}

// Keys while a screen is open: it takes all of them but quitting.
function screenKey(key: Key) {
  const current = open!
  if (matchesShortcut(key, "ctrl+c") || matchesShortcut(key, "ctrl+q")) {
    return false
  }
  const name = key.name === "char" ? (key.ctrl ? `ctrl+${key.base}` : key.text.toLowerCase()) : key.name
  const keys = current.page?.keys ?? {}
  if (name === "escape") {
    void screenAction(keys.escape ?? "close")
    return true
  }
  const field = current.page?.input ?? null
  if (field !== null) {
    if (name === "enter") {
      current.state.value = current.value
    } else if (key.name === "paste" || (key.name === "char" && !key.ctrl && !key.alt)) {
      current.value += key.text.replace(/[\r\n]/g, "")
      app.redraw()
      return true
    } else if (key.name === "backspace") {
      current.value = current.value.slice(0, -1)
      app.redraw()
      return true
    }
  }
  const action = keys[name]
  if (action !== undefined) {
    void screenAction(action)
    return true
  }
  if (scrollKey(current, name)) {
    app.redraw()
  }
  return true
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

// The top bar's branch, and its dirty mark, which Textual probes every two seconds.
setInterval(() => {
  void client
    .info(true)
    .then((info) => {
      if (info.branch !== model.branch || Boolean(info.dirty) !== model.dirty) {
        model.branch = info.branch
        model.dirty = Boolean(info.dirty)
        app.redraw()
      }
    })
    .catch(() => {})
}, 2_000)

// Screens with live numbers (the dashboard) ask to be laid out again every so often.
let refreshedAt = 0
setInterval(() => {
  const refresh = open?.page?.refresh ?? 0
  if (refresh > 0 && now() - refreshedAt >= refresh) {
    refreshedAt = now()
    void screenAction("")
  }
}, 250)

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
    const widget = state.question?.widget
    if (widget) {
      focusWidget(widget)
    }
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

let serverPath = ""

// `symphony --resume`: the picker comes first. A session from this workspace opens here; one from
// another goes back to the launcher, which serves that workspace instead.
async function resumePicked(id: string, saved: string) {
  const pick = process.env.SYMPHONY_TUI_PICK ?? ""
  if (saved && saved !== serverPath && pick) {
    writeFileSync(pick, id)
    quit()
    return
  }
  await openSession(id)
}

async function openSession(resume: string | undefined) {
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
  app.redraw()
  void follow()
}

async function start() {
  try {
    const info = await client.info()
    serverPath = info.path
    workspace = displayPath(info.path)
    model.branch = info.branch
    if (process.env.SYMPHONY_TUI_PICK) {
      await openScreen("resume", "")
      return
    }
    await openSession(process.env.SYMPHONY_TUI_SESSION || undefined)
  } catch (error) {
    presenter.addNotice(`Offline · ${(error as Error).message}`, "error")
    app.redraw()
  }
}

// json-render, loaded the first time a card shows. Natively its zod and core run in a Node island
// (scriptc's libnode pack), so a session without cards never starts Node; a build that cannot load
// it still runs, and draws each card as a note instead.
let genuiLoading = false

function loadGenui() {
  if (genuiLoading) {
    return
  }
  genuiLoading = true
  void import("./genui.ts")
    .then((module) => {
      const draw = module.drawCards
      const firstFocus = module.firstFocus
      genui = { draw, firstFocus }
      app.redraw()
    })
    .catch((error: Error) => {
      genuiError = error.message.split("\n")[0] || "json-render failed to load"
      app.redraw()
    })
}

void start()
