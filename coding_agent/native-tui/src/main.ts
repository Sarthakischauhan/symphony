// Symphony's terminal client. `symphony` starts the local server and runs
// this with SYMPHONY_SERVER_URL and SYMPHONY_SERVER_TOKEN; `symphony attach`
// runs it against a server already up. Everything on screen is drawn from
// the session's event stream and the server's terminal routes.

import { writeFileSync } from "node:fs"

import { type Frame, type Key, matchesShortcut, runApp, Textarea, text } from "tui"

import { type Catalog, createClient, type Payload } from "./api.ts"
import { attach, type Attachment, droppedImagePaths, MAX_IMAGES } from "./images.ts"
import { activeMention, completeMention, type FileMatch, type Menu, menuFor, moveSelection, questionMenu } from "./menu.ts"
import { applyPalette, colors } from "./palette.ts"
import type { Placement, UiCard } from "./ui/cards.ts"
import type { Hooks } from "./ui/render.ts"
import { drawScreen, type OpenScreen, screenHit, scrollKey } from "./screens.ts"
import { type AppState, createState, grouped, recordOf, type Subagent, type ToolCall } from "./state.ts"
import { diagramDrawn, draw, type Hit, type Recent, type Selection, selectionText, setDiagrams, setSubagents, type ViewModel } from "./view.ts"

const origin = process.env.SYMPHONY_SERVER_URL ?? ""
const token = process.env.SYMPHONY_SERVER_TOKEN ?? ""
if (!origin || !token) {
  process.stderr.write("symphony-tui: run it through `symphony` or `symphony attach URL`; no server was given.\n")
  process.exit(2)
}

const client = createClient(origin, token)
const presenter = createState()
setSubagents(presenter.subagentOf)
// Mermaid fences in replies: drawn once by the server, then kept.
const diagramsAsked = new Set<string>()
setDiagrams((source, width) => {
  const key = `${width}|${source}`
  if (diagramsAsked.has(key) || !client.sessionId) {
    return
  }
  diagramsAsked.add(key)
  void client.diagram(source, width).then(
    (rows) => {
      diagramDrawn(source, width, rows)
      app.redraw()
    },
    () => {
      diagramDrawn(source, width, null)
      app.redraw()
    },
  )
})
const { state } = presenter
const queue: string[] = []
// What the composer holds beside its text: the images it attached and the long pastes in it, and
// those of each queued message, sent with it.
let attached: Attachment[] = []
let pasted: string[] = []
const extras = new Map<string, { images: Attachment[]; pasted: string[] }>()
// The subagent whose own screen is open, what the server says the user may do with it, and the
// parent's scroll to come back to; the transcript text the mouse selected; the last tool row and
// wheel event, for double clicks and wheel speed. Declared before the app draws its first frame.
let child: string | null = null
let childThread: { status: string; can_reply: boolean; can_fork: boolean; detail?: string } | null = null
let parentScroll = 0
let childPoll: ReturnType<typeof setInterval> | null = null
let selection: Selection | null = null
let selecting = false
let transcriptAt: ReturnType<typeof draw>["transcript"] | null = null
let moved = false
let lastToolClick: { call: ToolCall | null; at: number } = { call: null, at: 0 }
let lastWheel = 0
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
let promptCursor: () => number = () => draft.length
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
  draw: (frame: Frame, placements: Placement[], hooks: Hooks) => void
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
  reveal: null,
  lastMax: -1,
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

// --- interfaces in the transcript ----------------------------------------------------

// What Ctrl+O can move into, oldest first: generate_ui cards that still take input.
type Target = { card: UiCard; id: string }

function targetsInView() {
  const found: Target[] = []
  // On a subagent's screen, that subagent's cards.
  const sub = child !== null ? state.subagents.get(child) : undefined
  const shown = sub !== undefined ? (sub.view.state as AppState["state"]) : state
  for (const entry of shown.entries) {
    for (const item of entry.kind === "process" ? entry.items : [entry]) {
      if (item.kind === "ui" && item.card.status !== "done" && currentFrame !== null && genui !== null) {
        const focus = genui.firstFocus
        const id = focus(currentFrame, item.card)
        if (id !== null) {
          found.push({ card: item.card, id })
        }
      }
    }
  }
  return found
}

// The card that has the keys, if any: tui's focus is on one of its parts.
function focusedCard(targets: Target[]) {
  const focused = currentFrame?.focused ?? "prompt"
  return targets.findIndex((target) => focused.startsWith(target.id.slice(0, target.id.indexOf(":") + 1)))
}

// Ctrl+O: into the newest card, then on to older ones, then back out to the composer.
function cycleCards() {
  const targets = targetsInView()
  if (!targets.length) {
    presenter.showBanner("No live interfaces", "An agent draws them with the generate_ui tool", 2)
    return
  }
  const at = focusedCard(targets)
  const next = at === 0 ? null : at < 0 ? targets[targets.length - 1] : targets[at - 1]
  model.reveal = next !== null ? next.card : null
  if (currentFrame !== null) {
    currentFrame.focused = next !== null ? next.id : "prompt/field"
  }
  app.redraw()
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
  if (child !== null && childKey(key, false)) {
    return true
  }
  if (matchesShortcut(key, "ctrl+y")) {
    copySelection()
    return true
  }
  if (matchesShortcut(key, "escape") && selection !== null) {
    selection = null
    return true
  }
  if (key.name === "paste" && pasteImages(key.text)) {
    return true
  }
  if (key.name === "paste" && (key.text.length > 100 || /[\r\n]/.test(key.text))) {
    // Shown as a "[N chars]" marker, as Textual's composer does; sent in full.
    pasted.push(key.text)
    const at = Math.max(0, Math.min(draft.length, promptCursor()))
    prompt(draft.slice(0, at) + pasteMarker(key.text) + draft.slice(at))
    app.redraw()
    return true
  }
  if (matchesShortcut(key, "ctrl+g")) {
    void openScreen("subagents", "")
    return true
  }
  if (matchesShortcut(key, "ctrl+o")) {
    cycleCards()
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

// The tui theme from the palette in effect: json-render cards and tui's own parts draw with it.
function themeFor() {
  return {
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
  }
}

// --- the app ------------------------------------------------------------------------

const app = runApp({
  view(frame) {
    model.now = now()
    model.scroll = scroll
    model.selection = child === null ? selection : null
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
        promptCursor = () => root.state.cursor
        model.composerRows = Math.max(1, Math.min(10, root.api.rows(columns)))
        const sub = child !== null ? state.subagents.get(child) : undefined
        const shown = sub !== undefined ? childModel(sub) : model
        const layout = draw(frame, shown)
        maxScroll = layout.maxScroll
        scroll = layout.scroll
        model.lastMax = layout.maxScroll
        model.reveal = null
        pageRows = Math.max(1, layout.transcriptHeight - 1)
        hits = layout.hits
        transcriptAt = layout.transcript
        if (sub === undefined || childThread?.can_reply === true) {
          Textarea.Field(root, layout.field)
          openMarkersOnClick(frame)
        }
        currentFrame = frame
        drawCards(frame, layout.cards)
        if (state.focusCard !== null && genuiError) {
          // Without json-render the run's wait is answered as a question, in words.
          const card = state.focusCard
          state.focusCard = null
          state.question = {
            requestId: card.requestId, question: card.title, choices: [], kind: "", tool: "generate_ui",
            selected: 0, descriptions: {}, multi: false, fallback: "",
          }
          card.requestId = ""
        }
        if (state.focusCard !== null && genui !== null) {
          const focus = genui.firstFocus
          const id = focus(frame, state.focusCard)
          if (id !== null) {
            model.reveal = state.focusCard
            frame.focused = id
            state.focusCard = null
          }
        }
        if (focusPrompt) {
          frame.focused = "prompt/field"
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
          // The page is over everything: the wheel and clicks are its own, not those of the
          // composer or a card underneath, and the keys start at the composer, which routes them.
          for (const region of frame.regions) {
            region.mouse = null
            region.wheel = null
            region.press = null
          }
          if (!frame.focused.startsWith("prompt")) {
            frame.focused = "prompt/field"
          }
        }
      },
    )
  },
  keys: (key, frame) => onKey(key, frame),
  // Drags too, so transcript text can be selected; Shift+drag still selects in the terminal.
  mouse: true,
  theme: themeFor(),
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
  if (matchesShortcut(key, "ctrl+y")) {
    copySelection()
    return true
  }
  if (matchesShortcut(key, "escape") && selection !== null) {
    selection = null
    frame.redraw()
    return true
  }
  if (child !== null && childKey(key, true)) {
    return true
  }
  if (matchesShortcut(key, "ctrl+g")) {
    void openScreen("subagents", "")
    return true
  }
  if (matchesShortcut(key, "ctrl+o") && !frame.focused.startsWith("prompt")) {
    cycleCards()
    return true
  }
  if (matchesShortcut(key, "escape") && !frame.focused.startsWith("prompt")) {
    // Esc in an interface hands the keys back to the composer; the interface stays as it is.
    frame.focused = "prompt/field"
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

// --- selecting transcript text ---------------------------------------------------------------

// The transcript line and column under a cell of the screen.
function pointAt(x: number, y: number) {
  const at = transcriptAt
  if (at === null) {
    return null
  }
  const line = Math.max(0, Math.min(at.lines.length - 1, at.offset + y - at.top))
  return { line, column: Math.max(0, x - at.left) }
}

// Press on transcript text starts a selection, a drag extends it (scrolling at the edges), a
// release without a drag clears it. Returns whether the mouse event was a selection's.
function selectMouse(mouse: NonNullable<Key["mouse"]>, onHit: boolean) {
  const at = transcriptAt
  if (mouse.action === "press" && mouse.button === "left") {
    selection = null
    const inside = at !== null && mouse.y >= at.top && mouse.y < at.top + Math.max(1, pageRows + 1)
    if (onHit || !inside) {
      return false
    }
    const point = pointAt(mouse.x, mouse.y)
    selecting = point !== null
    selection = point !== null ? { from: point, to: point } : null
    moved = false
    return selecting
  }
  if (mouse.action === "drag" && selecting && selection !== null && at !== null) {
    if (mouse.y < at.top) {
      scroll = Math.min(maxScroll, scroll + 1)
    } else if (mouse.y > at.top + pageRows) {
      scroll = Math.max(0, scroll - 1)
    }
    const point = pointAt(mouse.x, Math.max(at.top, Math.min(at.top + pageRows, mouse.y)))
    if (point !== null) {
      selection = { from: selection.from, to: point }
      moved = true
    }
    return true
  }
  if (mouse.action === "release" && selecting) {
    selecting = false
    if (!moved) {
      selection = null
    }
    return true
  }
  return mouse.action === "move" || mouse.action === "drag" || mouse.action === "release"
}

// Ctrl+Y: the selection to the clipboard (OSC 52, so it works over SSH too).
function copySelection() {
  if (selection === null || transcriptAt === null) {
    presenter.showBanner("Select transcript text with the mouse first", "drag over it, then Ctrl+Y", 2)
    return
  }
  const text = selectionText(transcriptAt.lines, selection)
  currentFrame?.copy(text)
  presenter.showBanner(`Copied ${grouped(text.length)} characters`, "", 2)
}

// Lines one wheel event moves: three for a mouse wheel's notch, one inside the stream of events a
// trackpad sends, so a flick glides instead of leaping.
function wheelLines() {
  const at = now()
  const lines = at - lastWheel < 0.05 ? 1 : 3
  lastWheel = at
  return lines
}

function onMouse(key: Key, frame: Frame) {
  const mouse = key.mouse!
  if (mouse.action === "move" || (mouse.action === "drag" && !selecting)) {
    // The pointer only moved: nothing to draw.
    return true
  }
  if (open !== null) {
    if (mouse.action === "scroll-up" || mouse.action === "scroll-down") {
      const lines = wheelLines()
      for (let step = 0; step < lines; step++) {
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
  if (mouse.action !== "scroll-up" && mouse.action !== "scroll-down" && selectMouse(mouse, hit !== undefined && hit.kind !== "transcript" || hit?.click !== undefined)) {
    frame.redraw()
    return true
  }
  if (mouse.action === "scroll-up" || mouse.action === "scroll-down") {
    const step = mouse.action === "scroll-up" ? -1 : 1
    if (hit !== undefined && hit.kind === "menu" && menu !== null) {
      // The wheel moves the highlight and stops at the ends.
      menu.selected = Math.max(0, Math.min(menu.choices.length - 1, menu.selected + step))
    } else {
      scroll = Math.max(0, Math.min(maxScroll, scroll - step * wheelLines()))
    }
    frame.redraw()
    return true
  }
  if (mouse.action !== "press" || mouse.button !== "left" || hit === undefined) {
    return false
  }
  if (hit.kind === "tasks") {
    void openScreen("dashboard", "")
  } else if (hit.kind === "artifacts") {
    void openScreen("artifacts", JSON.stringify([...state.artifacts.values()]))
  } else if (hit.kind === "model") {
    void runCommand("model", "")
  } else if (hit.kind === "cost") {
    void openScreen("cost", JSON.stringify(state.modelCosts))
  } else if (hit.kind === "approval" && state.question !== null) {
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
    } else if (click.kind === "thought") {
      click.thought.expanded = !click.thought.expanded
      presenter.changed()
    } else if (click.kind === "image") {
      void openScreen("image", JSON.stringify(click.image))
    } else if (click.kind === "paste") {
      void openScreen("paste", click.text)
    } else if (click.kind === "subagent") {
      const sub = presenter.subagentOf(click.call)
      if (sub === null) {
        presenter.showBanner("Child is starting; its session will be available shortly.", "", 2)
      } else {
        openChild(sub.id)
      }
    } else if (click.kind === "detail") {
      openDetails(click.call)
    } else if (click.kind === "tool" && click.call.name === "generate_image" && click.call.status === "done" && click.call.args.path) {
      // A generated image opens its preview, as Textual's image chip does.
      const path = String(click.call.args.path)
      const absolute = path.startsWith("/") ? path : `${serverPath}/${path}`
      void openScreen("image", JSON.stringify({ filename: absolute.slice(absolute.lastIndexOf("/") + 1), path: absolute }))
    } else if (click.kind === "tool") {
      // A click opens the card in place; a second click on it soon after opens its details drawer.
      const at = now()
      if (lastToolClick.call === click.call && at - lastToolClick.at < 0.4) {
        lastToolClick = { call: null, at: 0 }
        openDetails(click.call)
        return true
      }
      lastToolClick = { call: click.call, at }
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

// The details drawer of a finished call: its views (Diff, Output, Arguments, ...), laid out by the server.
function openDetails(call: ToolCall) {
  if (call.status === "preparing" || call.status === "running" || call.name === "thought") {
    return
  }
  void openScreen("tool", JSON.stringify(recordOf(call)))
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
  selection = null
  presenter.reset()
  closeChild()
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

function drawCards(frame: Frame, placements: Placement[]) {
  if (placements.length || state.cards.size) {
    loadGenui()
  }
  if (genui !== null) {
    const draw = genui.draw
    draw(frame, placements, { changed: () => app.redraw(), exited: cardExited, sent: cardSent })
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

// A card's send action ran: the agent hears of it as a message, after any run in progress, and the
// keys go back to the composer, as after a message the user typed. Ctrl+O goes back into the card.
// A card a subagent showed messages that subagent instead, which refuses once it has finished.
function cardSent(card: UiCard, name: string, values: unknown) {
  focusPrompt = true
  const message = `[ui ${card.id}] ${name} ${JSON.stringify(values ?? {})}`
  const owner = cardOwner(card)
  if (owner !== null) {
    void replyToChild(owner, message)
  } else {
    sendMessage(message)
  }
  app.redraw()
}

function cardOwner(card: UiCard): string | null {
  for (const [id, sub] of state.subagents) {
    if ((sub.view.state as AppState["state"]).cards.get(card.id) === card) {
      return id
    }
  }
  return null
}

// A generate_ui card ran its exit action: a waiting one answers the run with its result and state.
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

function pasteMarker(content: string) {
  return `[${grouped(content.length)} chars]`
}

// The composer's paste markers, each replaced by its paste in turn; pastes whose marker was
// deleted are dropped.
function expandPastes(value: string) {
  let expanded = value
  let from = 0
  const kept: string[] = []
  for (const content of pasted) {
    const marker = pasteMarker(content)
    const at = expanded.indexOf(marker, from)
    if (at < 0) {
      continue
    }
    expanded = expanded.slice(0, at) + content + expanded.slice(at + marker.length)
    from = at + content.length
    kept.push(content)
  }
  pasted = kept
  return expanded
}

function compactPastes(text: string, contents: string[]) {
  let compacted = text
  for (const content of contents) {
    const at = compacted.indexOf(content)
    if (at >= 0) {
      compacted = compacted.slice(0, at) + pasteMarker(content) + compacted.slice(at + content.length)
    }
  }
  return compacted
}

// The marker under the cursor: a paste's or an image's, as Textual's composer finds it on a click.
function markerAtCursor(): { kind: "paste" | "image"; text: string } | null {
  const cursor = promptCursor()
  let from = 0
  for (const content of pasted) {
    const marker = pasteMarker(content)
    const at = draft.indexOf(marker, from)
    if (at < 0) {
      continue
    }
    if (cursor >= at && cursor <= at + marker.length) {
      return { kind: "paste", text: content }
    }
    from = at + marker.length
  }
  for (const image of attached) {
    const at = draft.indexOf(image.marker)
    if (at >= 0 && cursor >= at && cursor <= at + image.marker.length) {
      return { kind: "image", text: JSON.stringify({ filename: image.filename, path: image.path, media_type: image.mediaType }) }
    }
  }
  return null
}

// A click in the composer moves its cursor first; one that lands on a marker opens what it stands for.
function openMarkersOnClick(frame: Frame) {
  const region = frame.regions[frame.regions.length - 1]
  if (region === undefined || !region.owner.startsWith("prompt")) {
    return
  }
  const inner = region.mouse
  region.mouse = (key: Key) => {
    const taken = inner !== null ? inner(key) : false
    if (taken && key.mouse?.action === "press") {
      const found = markerAtCursor()
      if (found !== null) {
        void openScreen(found.kind, found.text)
      }
    }
    return taken
  }
}

function submitPrompt(value: string) {
  const textValue = expandPastes(value).trim()
  if (child !== null && state.question === null) {
    // A reply into the running subagent; a finished one is never restarted.
    prompt("")
    if (textValue) {
      void replyToChild(child, textValue)
    }
    return
  }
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
  const used = attached.filter((image) => textValue.includes(image.marker))
  extras.set(textValue, { images: used, pasted })
  attached = []
  pasted = []
  if (state.busy) {
    // A follow-up can be written while the agent works; it goes after the run, first in, first out.
    queue.push(textValue)
    return
  }
  void runTurn(textValue)
}

// A paste that is only image files: each attached, its `[Image N]` marker typed where the paste was.
function pasteImages(text: string) {
  const paths = droppedImagePaths(text)
  if (!paths.length) {
    return false
  }
  const markers: string[] = []
  for (const path of paths) {
    if (attached.length >= MAX_IMAGES) {
      presenter.showBanner(`At most ${MAX_IMAGES} images can go with one message`, "", 2.5)
      break
    }
    let image: Attachment | string
    try {
      image = attach(path, `[Image ${attached.length + 1}]`)
    } catch (error) {
      image = (error as Error).message
    }
    if (typeof image === "string") {
      presenter.showBanner(`Could not attach ${path}`, image, 3)
      continue
    }
    attached.push(image)
    markers.push(image.marker)
  }
  if (markers.length) {
    prompt(`${draft}${draft && !/\s$/.test(draft) ? " " : ""}${markers.join(" ")} `)
  }
  app.redraw()
  return true
}

// A message from an interface: never an answer to a pending question.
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
  // Into the run in progress: the model reads it at its next step.
  const text = queue[0]
  void client.steer(text).then(
    (accepted) => {
      if (accepted && queue[0] === text) {
        queue.shift()
        extras.delete(text)
      } else if (!accepted) {
        presenter.addNotice("Message remains queued until the current run finishes.")
      }
      app.redraw()
    },
    () => {
      presenter.addNotice("Message remains queued until the current run finishes.")
      app.redraw()
    },
  )
}

function editQueued() {
  if (!queue.length) {
    return
  }
  if (draft) {
    presenter.addNotice("Clear the composer before editing a queued message.")
    return
  }
  const text = queue.shift()!
  const extra = extras.get(text)
  extras.delete(text)
  attached = extra?.images ?? []
  pasted = extra?.pasted ?? []
  prompt(compactPastes(text, pasted))
}

async function runTurn(message: string) {
  scroll = 0
  const extra = extras.get(message) ?? { images: [], pasted: [] }
  extras.delete(message)
  presenter.startTurn(
    message,
    extra.images.map((image) => ({
      number: image.marker.slice(7, -1), filename: image.filename, mediaType: image.mediaType, path: image.path, summary: "",
    })),
    extra.pasted,
  )
  app.redraw()
  try {
    const done = await client.run(
      message,
      extra.images.map((image) => ({ filename: image.filename, media_type: image.mediaType, data_url: image.dataUrl })),
    )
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
  if (type === "copy") {
    // OSC 52: the terminal puts it on the clipboard, over SSH too.
    currentFrame?.copy(String(effect.text ?? ""))
    if (effect.notice) {
      presenter.showBanner(String(effect.notice), "", 2)
    }
  } else if (type === "notice") {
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
    // Live cards recolor with everything else.
    const theme = themeFor()
    const target = app.frame.theme
    target.primary = theme.primary
    target.success = theme.success
    target.destructive = theme.destructive
    target.muted = theme.muted
    target.highlight = theme.highlight
    target.code = theme.code
    target.link = theme.link
    target.border = theme.border
    target.match = theme.match
    target.disabled = theme.disabled
    target.active = theme.active
    target.warning = theme.warning
    target.info = theme.info
    target.selection = theme.selection
    target.focusBorder = theme.focusBorder
  } else if (type === "screen") {
    await openScreen(String(effect.screen), String(effect.argument ?? ""))
  } else if (type === "update_answer") {
    const answerPath = process.env.SYMPHONY_TUI_UPDATE_ANSWER ?? ""
    if (answerPath) {
      writeFileSync(answerPath, effect.accept ? "yes" : "no")
    }
    quit()
  } else if (type === "onboarded") {
    if (effect.ready) {
      await openSession(process.env.SYMPHONY_TUI_SESSION || undefined)
    } else {
      quit()
    }
  } else if (type === "subagent") {
    openChild(String(effect.child_id ?? ""))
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

async function refreshDiscoveredModels() {
  const session = client.sessionId
  try {
    const fresh = await client.catalog(true)
    if (client.sessionId === session) {
      // Keep newer command state if a slash command ran while discovery was pending.
      catalog = catalog === null ? fresh : { ...catalog, models: fresh.models }
      refreshMenu()
      app.redraw()
    }
  } catch {
    // The initial catalog still works offline.
  }
}

// --- subagents -------------------------------------------------------------------------------

// The subagent's own screen: its transcript, heading and hint, drawn as the main one is.
function childModel(sub: Subagent): ViewModel {
  const thread = childThread
  let hint = "Esc back"
  if (thread?.can_reply) {
    hint = "Enter sends · Esc back · Ctrl+X stop child"
  } else if (thread?.can_fork) {
    hint = "Finished · F fork into a new conversation · Esc back"
  } else if (thread !== null) {
    hint = `${thread.status.slice(0, 1).toUpperCase()}${thread.status.slice(1)} · Esc back`
  }
  const childState = sub.view.state as AppState["state"]
  return {
    ...model,
    state: childState,
    welcome: null,
    child: {
      label: sub.label,
      heading: [
        `${sub.label} · ${sub.status} · ${sub.modelId || childState.model}${thread?.detail ?? ""}`,
        `child ${sub.id.slice(0, 8)} ← parent ${sub.parentId.slice(0, 8)}`,
      ],
      hint,
      composer: thread?.can_reply === true,
    },
  }
}

function openChild(id: string) {
  if (!state.subagents.has(id)) {
    presenter.addNotice("Child session not found for this parent.", "error")
    app.redraw()
    return
  }
  if (child === null) {
    parentScroll = scroll
  }
  child = id
  childThread = null
  scroll = 0
  void refreshThread()
  childPoll ??= setInterval(() => void refreshThread(), 1000)
  app.redraw()
}

function closeChild() {
  if (child === null) {
    return
  }
  child = null
  childThread = null
  if (childPoll !== null) {
    clearInterval(childPoll)
    childPoll = null
  }
  scroll = parentScroll
  focusPrompt = true
  app.redraw()
}

async function refreshThread() {
  const id = child
  if (id === null) {
    return
  }
  try {
    const reply = await client.children("thread", id)
    if (child === id) {
      childThread = reply.thread ?? null
    }
  } catch {
    // The child's actions stay as they were until the server answers again.
  }
  app.redraw()
}

async function childAction(action: string) {
  const id = child
  if (id === null) {
    return
  }
  try {
    const reply = await client.children(action, id)
    if (action === "fork" && (reply.effects ?? []).some((effect) => effect.type === "session")) {
      closeChild()
    }
    for (const effect of reply.effects ?? []) {
      await applyEffect(effect)
    }
  } catch (error) {
    presenter.addNotice((error as Error).message, "error")
  }
  void refreshThread()
}

async function replyToChild(id: string, text: string) {
  try {
    const reply = await client.children("message", id, text)
    if ((reply.effects ?? []).length) {
      for (const effect of reply.effects ?? []) {
        await applyEffect(effect)
      }
    } else {
      state.subagents.get(id)?.view.addUser(text)
    }
  } catch (error) {
    presenter.addNotice((error as Error).message, "error")
  }
  void refreshThread()
  app.redraw()
}

// Keys on a subagent's screen. `q` and `f` act only when no composer takes text.
function childKey(key: Key, bare: boolean) {
  if (matchesShortcut(key, "escape") && state.question === null && menu === null) {
    closeChild()
    return true
  }
  if (matchesShortcut(key, "ctrl+x")) {
    void childAction("stop")
    return true
  }
  if (bare && key.name === "char" && key.alone && !key.ctrl && !key.alt) {
    if (key.text === "q") {
      closeChild()
      return true
    }
    if (key.text === "f" && childThread?.can_fork) {
      void childAction("fork")
      return true
    }
  }
  return false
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
  const name = key.name === "char" ? (key.ctrl ? `ctrl+${key.base}` : key.text.toLowerCase()) : key.name === "tab" && key.shift ? "shift+tab" : key.name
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
  void refreshDiscoveredModels()
  await refreshRecent()
}

async function loadHistory(id: string) {
  try {
    const restored = await client.history()
    presenter.loadHistory(restored.items, id)
    applyChrome(restored.chrome)
    const saved = await client.children("restore").catch(() => ({ children: [] as Payload[] }))
    presenter.restoreSubagents(saved.children ?? [])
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

// The top bar's count of live background jobs and subagents, which can outlive a run.
setInterval(() => {
  if (!client.sessionId) {
    return
  }
  void client.tasks().then(
    (count) => {
      if (count !== state.tasks) {
        state.tasks = count
        app.redraw()
      }
    },
    () => {},
  )
}, 2000)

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
  if (event === "chrome") {
    applyChrome(payload)
  }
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
  void refreshDiscoveredModels()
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
    if (process.env.SYMPHONY_TUI_UPDATE) {
      // Before Symphony starts: only the question whether to install a newer release.
      await openScreen("update", process.env.SYMPHONY_TUI_UPDATE)
      return
    }
    if (process.env.SYMPHONY_TUI_ONBOARD) {
      // No provider yet: the wizard first; the session opens once one is set up.
      await openScreen("login", "")
      return
    }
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
  void import("./ui/render.ts")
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
