// Draw the whole screen from state, at the cells the Textual interface uses:
// coding_agent/tui/theme.toml's layout (page inset 3, gutter 3, one blank row
// between blocks), chrome.py's top bar and footer, welcome.py's start card,
// composer.py's approval card, and the transcript rows of process.py,
// tool_views.py and transcript.py.

import { type Color, type Frame, paint, text, widthOf } from "tui"

import type { RichRow, Welcome } from "./api.ts"
import { cardHeight, type Placement, type UiCard } from "./ui/cards.ts"
import type { Menu } from "./menu.ts"
import { renderMarkdown } from "./markdown.ts"
import { APPROVAL_CHOICES, APPROVAL_TOOLS, colors, literal, SHIMMER_COLORS, themeVersion, WORKING_COLORS } from "./palette.ts"
import { grouped, thoughtDuration } from "./state.ts"
import type { AppState, Entry, ImageChip, Item, Question, Subagent, Thinking, Thought, ToolCall } from "./state.ts"
import { cropRow, lookup, merge, rowWidth, wrapText } from "./text.ts"
import { cardSummary, clip, headerTarget, toolHeader, toolLabel } from "./tools.ts"
import type { Row, Style } from "./text.ts"

const PAGE = 3
const GUTTER = 3


// What a click on a transcript row does: open a card or a fold, or answer a recent-session row.
type Click =
  | { kind: "tool"; call: ToolCall }
  | { kind: "fold"; item: Extract<Item, { kind: "group" | "summary" }> }
  | { kind: "recent"; index: number }
  | { kind: "thought"; thought: Thought }
  | { kind: "detail"; call: ToolCall }
  | { kind: "subagent"; call: ToolCall }
  | { kind: "image"; image: ImageChip }
  | { kind: "paste"; text: string }

type Point = { line: number; column: number }
type Selection = { from: Point; to: Point }

// `from` before `to`, whichever way the mouse dragged.
function ordered(selection: Selection): Selection {
  const { from, to } = selection
  return from.line < to.line || (from.line === to.line && from.column <= to.column) ? selection : { from: to, to: from }
}

// The columns of line `index` a selection covers, from its left edge; null when it covers none.
function selectedColumns(selection: Selection, index: number): [number, number] | null {
  const { from, to } = ordered(selection)
  if (index < from.line || index > to.line) {
    return null
  }
  return [index === from.line ? from.column : 0, index === to.line ? to.column + 1 : Number.MAX_SAFE_INTEGER]
}

// A row with the cells between columns `start` and `end` (from where the row is drawn) highlighted.
function highlightRow(row: Row, start: number, end: number): Row {
  const out: Row = []
  let column = 0
  for (const part of row) {
    for (const ch of part.text) {
      const width = widthOf(ch)
      const inside = column + width > start && column < end
      const style = inside ? merge(part.style, { bg: colors.overlay, fg: colors.foreground }) : part.style
      const last = out[out.length - 1]
      if (last !== undefined && last.style === style) {
        last.text += ch
      } else {
        out.push({ text: ch, style })
      }
      column += width
    }
  }
  return out
}

// The selected text, line by line, as the reader sees it (trailing spaces dropped).
function selectionText(lines: Line[], selection: Selection) {
  const { from, to } = ordered(selection)
  const out: string[] = []
  for (let index = from.line; index <= to.line && index < lines.length; index++) {
    const line = lines[index]
    const range = selectedColumns(selection, index)
    if (range === null) {
      continue
    }
    let column = line.x
    let text = ""
    for (const part of line.row) {
      for (const ch of part.text) {
        if (column >= range[0] && column < range[1]) {
          text += ch
        }
        column += widthOf(ch)
      }
    }
    out.push(text.replace(/\s+$/, ""))
  }
  return out.join("\n")
}

// A click on part of a row: columns `from` to `to` of the block's row `row`.
type Span = { row: number; from: number; to: number; click: Click }

type Block = { rows: Row[]; top: number; bottom: number; x: number; click?: Click; clicks?: (Click | undefined)[]; ui?: UiCard; spans?: Span[] }

// A rendered Rich row from the server as styled segments.
function richRow(row: RichRow): Row {
  return row.map((part) => ({ text: part.t, style: part.s }))
}

type Recent = { id: string; title: string; age: string }

type Line = { x: number; row: Row; click?: Click; ui?: UiCard; uiRow?: number; spans?: Span[] }

// Something the mouse can press, where it was drawn.
type Hit = {
  kind: "approval" | "menu" | "transcript" | "send-now" | "edit-queued" | "tasks" | "artifacts" | "model" | "cost"
  y: number
  x: number
  columns: number
  choice: number
  click?: Click
  // Where the row's text starts, for clicks inside it.
  left?: number
}

type ViewModel = {
  state: AppState["state"]
  workspace: string
  welcome: Welcome | null
  recent: Recent[]
  tipIndex: number
  scroll: number
  composerRows: number
  now: number
  menu: Menu | null
  queued: string[]
  branch: string
  dirty: boolean
  // A card the keyboard just moved into, to scroll into view once.
  reveal: UiCard | null
  // Transcript text the mouse selected, from one line and column to another (inclusive of `from`).
  selection?: Selection | null
  // A subagent's own screen: its heading under the top bar, its hint under the composer, and
  // whether it takes a reply (a finished child shows no composer).
  child?: { label: string; heading: string[]; hint: string; composer: boolean } | null
  // The bottom offset the last frame could scroll to, so a reader scrolled up stays on the same
  // lines when output arrives below them. -1 before the first frame.
  lastMax: number
}

const TIPS: [string, string][] = [
  ["/context", "shows exactly what the model sees"],
  ["@", "suggests workspace paths as you type"],
  ["/diff", "opens the workspace diff"],
  ["ctrl+g", "lists running subagents"],
  ["ctrl+b", "shows live agents and their CPU, memory and disk"],
  ["/compact", "frees context and keeps recent messages"],
  ["shift+enter", "adds a new line without sending"],
  ["/theme", "previews color themes live"],
  ["/installed", "lists the skills and plugins in use"],
  ["symphony doctor", "finds and fixes setup problems"],
]

const RAINBOW = ["#ff5f5f", "#ffaf5f", "#ffff5f", "#5fff5f", "#5fffff", "#5fafff", "#af5fff"]
const NOTICE = { info: "#707070", warning: "#d7a84b", error: "#e06c75", success: "#70a879" }

function toInput(style: Style) {
  return {
    fg: (style.fg ?? "default") as `#${string}`,
    bg: (style.bg ?? colors.background) as `#${string}`,
    bold: style.bold,
    italic: style.italic,
    underline: style.underline,
    strikethrough: style.strike,
    dim: style.dim,
    link: style.link,
  }
}

function drawRow(frame: Frame, x: number, y: number, row: Row, clipColumns: number) {
  const clip = { x, y, columns: Math.max(0, clipColumns), rows: 1 }
  let at = x
  for (const part of row) {
    at = text(frame, at, y, part.text, toInput(part.style), clip)
  }
  return at
}

function rightAlign(frame: Frame, right: number, y: number, row: Row) {
  const width = rowWidth(row)
  drawRow(frame, right - width, y, row, width)
}

// Python's round(), which rounds halves to even, as the welcome gradient does.
function pyRound(value: number) {
  const floor = Math.floor(value)
  const diff = value - floor
  if (Math.abs(diff - 0.5) < 1e-9) {
    return floor % 2 === 0 ? floor : floor + 1
  }
  return Math.round(value)
}

function gradient(lines: string[]) {
  const width = Math.max(1, ...lines.map((line) => [...line].length))
  return lines.map((line) => {
    const row: Row = []
    ;[...line].forEach((ch, index) => {
      const style = ch === " " ? { fg: colors.muted } : { fg: RAINBOW[pyRound((index * (RAINBOW.length - 1)) / Math.max(width - 1, 1))] }
      const last = row[row.length - 1]
      if (last && last.style.fg === style.fg) {
        last.text += ch
      } else {
        row.push({ text: ch, style })
      }
    })
    return row
  })
}

function contextChips(welcome: Welcome | null, agentsMd: boolean | null, width: number) {
  const count = (value: number | null, noun: string) => (value === null ? `${noun}s…` : `${value} ${noun}${value === 1 ? "" : "s"}`)
  const chips: [string, boolean | null][] = [
    [agentsMd !== false ? "AGENTS.md" : "no AGENTS.md", agentsMd],
    [count(welcome?.skills ?? null, "skill"), welcome ? welcome.skills > 0 : null],
    [count(welcome?.plugins ?? null, "plugin"), welcome ? welcome.plugins > 0 : null],
  ]
  if (welcome?.personality) {
    chips.push([`${welcome.personality} personality`, true])
  }
  const lines: Row[] = [[]]
  for (const [label, present] of chips) {
    const dot = present ? "●" : present === false ? "○" : "◌"
    const chip: Row = [
      { text: `${dot} `, style: { fg: present ? colors.string : colors.muted } },
      { text: label, style: { fg: present ? colors.foreground : colors.muted } },
    ]
    let line = lines[lines.length - 1]
    let gap = rowWidth(line) ? 3 : 0
    if (rowWidth(line) && rowWidth(line) + gap + rowWidth(chip) > width) {
      lines.push([])
      line = lines[lines.length - 1]
      gap = 0
    }
    if (gap) {
      line.push({ text: " ".repeat(gap), style: { fg: colors.muted } })
    }
    line.push(...chip)
  }
  return lines
}

// The start card: a rounded accent box with the logo, the tagline and what the session loaded.
function welcomeRows(model: ViewModel, width: number, height: number): Line[] {
  // The rows of the recent list, by identity, and the session each opens.
  const opens = new Map<Row, number>()
  const welcome = model.welcome
  const art = welcome?.art ?? []
  const artWidth = Math.max(0, ...art.map((line) => widthOf(line)))
  const inner = width - 6
  const agentsMd = welcome ? welcome.agents_md : null
  const tagline: Row = [{ text: "coding agent", style: { fg: colors.subtext } }]
  if (welcome?.version) {
    tagline.push({ text: ` · v${welcome.version}`, style: { fg: colors.muted } })
  }
  const card = (recentRows: number, pad: number) => {
    const sideBySide = recentRows > 0 && inner - artWidth - 3 >= 36
    const identity: Row[] = [...gradient(art), tagline, []]
    const recent = recentRows ? recentLines(model.recent.slice(0, recentRows), sideBySide ? inner - artWidth - 3 : inner) : []
    const marks = new Map<Row, number>()
    recent.forEach((row, index) => {
      if (index > 0) {
        marks.set(row, index - 1)
      }
    })
    let body: Row[]
    if (sideBySide) {
      identity.push(...contextChips(welcome, agentsMd, artWidth))
      body = []
      const rows = Math.max(identity.length, recent.length)
      for (let index = 0; index < rows; index++) {
        const left = identity[index] ?? []
        const right = recent[index] ?? []
        const joined: Row = [...left, { text: " ".repeat(Math.max(0, artWidth - rowWidth(left)) + 3), style: { fg: colors.muted } }, ...right]
        const mark = marks.get(right)
        if (mark !== undefined) {
          marks.set(joined, mark)
        }
        body.push(joined)
      }
    } else {
      identity.push(...contextChips(welcome, agentsMd, inner))
      body = recent.length ? [...identity, [], ...recent] : identity
    }
    const border = { fg: colors.accent }
    const fill = { fg: colors.muted }
    const rows: Row[] = [[{ text: `╭${"─".repeat(width - 2)}╮`, style: border }]]
    const padded = (row: Row): Row => [
      { text: "│", style: border },
      { text: "  ", style: fill },
      ...cropRow(row, inner, false),
      { text: " ".repeat(Math.max(0, inner - rowWidth(cropRow(row, inner, false))) + 2), style: fill },
      { text: "│", style: border },
    ]
    for (let index = 0; index < pad; index++) {
      rows.push(padded([]))
    }
    for (const row of body) {
      const line = padded(row)
      const mark = marks.get(row)
      if (mark !== undefined) {
        opens.set(line, mark)
      }
      rows.push(line)
    }
    for (let index = 0; index < pad; index++) {
      rows.push(padded([]))
    }
    rows.push([{ text: `╰${"─".repeat(width - 2)}╯`, style: border }])
    return rows
  }
  const count = model.recent.length
  let chosen: Row[] | null = null
  for (const [recentRows, pad] of [
    [count, 1],
    [Math.min(count, 3), 1],
    [Math.min(count, 3), 0],
    [0, 0],
  ]) {
    const rows = card(recentRows, pad)
    if (1 + rows.length <= height) {
      chosen = rows
      break
    }
  }
  const lines = (rows: Row[]): Line[] =>
    rows.map((row) => {
      const index = opens.get(row)
      return index === undefined ? { x: 0, row } : { x: 0, row, click: { kind: "recent", index } }
    })
  if (chosen === null) {
    return lines([...gradient(art), ...contextChips(welcome, agentsMd, width)])
  }
  const rows: Row[] = [[], ...chosen]
  if (1 + chosen.length + 2 <= height) {
    const tips = [...(agentsMd === false ? [["AGENTS.md", "in the project root gives Symphony standing instructions"]] : []), ...(model.recent.length ? [["click", "a recent conversation to pick it up where you left off"]] : []), ...TIPS]
    const [key, rest] = tips[model.tipIndex % tips.length]
    rows.push([], cropRow([
      { text: "   tip  ", style: { fg: colors.muted, bold: true } },
      { text: key, style: { fg: colors.subtext } },
      { text: ` ${rest}`, style: { fg: colors.muted } },
    ], width))
  }
  return lines(rows)
}

// Recent sessions, and which row opens which: index -1 for the heading.
function recentLines(recent: Recent[], width: number) {
  const lines: Row[] = [[{ text: "Recent", style: { fg: colors.accent, bold: true } }, { text: "  click to open", style: { fg: colors.muted } }]]
  for (const session of recent) {
    const age = session.age.replace(/ ago$/, "")
    const room = Math.max(1, width - widthOf(age) - 2)
    const title = cropRow([{ text: session.title.split(/\s+/).join(" ") || "Untitled conversation", style: { fg: colors.foreground } }], room)
    lines.push([...title, { text: " ".repeat(Math.max(0, room - rowWidth(title)) + 2), style: {} }, { text: age, style: { fg: colors.muted } }])
  }
  return lines
}

const KINDS: Record<string, string[]> = {
  read_file: ["Read", "Reading", "file", "files"],
  search: ["Searched", "Searching", "pattern", "patterns"],
  web_search: ["Searched", "Searching", "web query", "web queries"],
}

// "Read 3 files, Searched 2 patterns": a group's heading when the model gave no activity.
function tallyLabel(calls: ToolCall[]) {
  const running = calls.some((call) => call.status === "preparing" || call.status === "running")
  const counts = new Map<string, { kind: string[]; count: number; paths: Set<string> }>()
  for (const call of calls) {
    const kind = lookup(KINDS, call.name, ["Ran", "Running", "tool", "tools"])
    const key = kind.join("|")
    const bucket = counts.get(key) ?? { kind, count: 0, paths: new Set<string>() }
    const path = String(call.args.path ?? "")
    if (call.name === "read_file" && path) {
      if (!bucket.paths.has(path)) {
        bucket.paths.add(path)
        bucket.count++
      }
    } else {
      bucket.count++
    }
    counts.set(key, bucket)
  }
  return [...counts.values()]
    .filter((bucket) => bucket.count > 0)
    .map(({ kind, count }) => `${running ? kind[1] : kind[0]} ${count} ${count === 1 ? kind[2] : kind[3]}`)
    .join(", ")
}

function groupHeading(calls: ToolCall[], now: number): Row {
  let verb = ""
  let reason = ""
  for (const call of [...calls].reverse()) {
    if (call.verb || call.reason) {
      verb = call.verb
      reason = call.reason
      break
    }
  }
  if (!verb && !reason) {
    verb = tallyLabel(calls) || "0 tools"
  }
  verb = clip(verb, 60)
  const running = calls.some((call) => call.status === "preparing" || call.status === "running")
  const row: Row = []
  if (running) {
    const step = Math.floor(now / 0.12)
    ;[...verb].forEach((ch, index) => row.push({ text: ch, style: { fg: SHIMMER_COLORS[(index + step) % SHIMMER_COLORS.length], bold: true } }))
  } else {
    row.push({ text: verb, style: { fg: literal.summaryVerb, bold: true } })
  }
  if (reason) {
    row.push({ text: verb ? " · " : "", style: { fg: literal.summaryReason } })
    row.push({ text: clip(reason, 120), style: { fg: literal.summaryReason } })
  }
  const failed = calls.filter((call) => call.status === "failed").length
  if (failed) {
    row.push({ text: ` · ${failed} failed`, style: { fg: literal.failed, bold: true } })
  }
  return row
}

// A thought's markdown as one line of plain text: markers stripped, blocks joined with " · ".
function plainThought(source: string, limit: number) {
  const blocks = source
    .split(/\n\s*\n|\n(?=\s*(?:[-*+]|\d+\.|#{1,6})\s)/)
    .map((block) => block.replace(/^\s*(?:#{1,6}|[-*+]|\d+\.|>)\s+/gm, "").replace(/[*_`~]+/g, "").split(/\s+/).join(" ").trim())
    .filter(Boolean)
  return clip(blocks.join(" · "), limit)
}

function nestedRows(calls: ToolCall[]) {
  return nestedCallRows(calls).flat()
}

// Each call's rows behind the tree guide: one line, and a thought's text under it.
function nestedCallRows(calls: ToolCall[]) {
  return calls.map((call, index): Row[] => {
    const last = index === calls.length - 1
    if (call.name === "thought") {
      const rows: Row[] = [[
        { text: last ? "└" : "├", style: { fg: colors.muted } },
        { text: " ", style: {} },
        { text: call.label, style: { fg: colors.subtext } },
      ]]
      if (call.detail) {
        rows.push([
          { text: last ? " " : "│", style: { fg: colors.muted } },
          { text: ` ${plainThought(call.detail, 220)}`, style: { fg: colors.muted, italic: true } },
        ])
      }
      return rows
    }
    const color = call.status === "failed" ? colors.keyword : call.status === "done" ? colors.subtext : literal.toolLive
    const row: Row = [
      { text: last ? "└" : "├", style: { fg: colors.muted } },
      { text: " ", style: {} },
      { text: call.label || toolLabel(call.name)[0], style: { fg: color } },
    ]
    const target = headerTarget(call.detail || clip(cardSummary(call), 300))
    if (target) {
      row.push({ text: ` ${target}`, style: { fg: colors.muted } })
    }
    return [row]
  })
}

// Mermaid diagrams, drawn by the server (termaid) the first time a reply shows one: the rows by
// source and width, null when the server cannot draw them (the fence then stays a code block).
const MERMAID = /```mermaid\s*\n([\s\S]*?)```/gi
const diagrams = new Map<string, RichRow[] | null>()
let requestDiagram: (source: string, width: number) => void = () => {}

function setDiagrams(request: (source: string, width: number) => void) {
  requestDiagram = request
}

function diagramDrawn(source: string, width: number, rows: RichRow[] | null) {
  diagrams.set(`${width}|${source}`, rows)
}

// How many of a reply's diagrams are drawn: its rows change when one arrives.
function diagramsReady(text: string, width: number) {
  let ready = 0
  for (const match of text.matchAll(MERMAID)) {
    ready += diagrams.has(`${width}|${match[1].trim()}`) ? 1 : 0
  }
  return ready
}

// A reply: its markdown, and each mermaid fence as its diagram under the prose, as Textual's
// AssistantMessage does when the diagrams extra is installed.
function assistantRows(text: string, width: number): Row[] {
  const drawn: Row[][] = []
  const prose = (text || " ").replace(MERMAID, (fence, body: string) => {
    const source = body.trim()
    if (!source) {
      return fence
    }
    const key = `${width}|${source}`
    if (!diagrams.has(key)) {
      requestDiagram(source, width)
      drawn.push([[{ text: "Drawing diagram…", style: { fg: colors.muted, italic: true } }]])
      return ""
    }
    const rows = diagrams.get(key)
    if (rows === null || rows === undefined) {
      return fence
    }
    drawn.push(rows.map(richRow))
    return ""
  })
  const rows = renderMarkdown(prose.trim() || " ", width)
  for (const diagram of drawn) {
    rows.push([], ...diagram)
  }
  return rows
}

// A user prompt: long pastes behind a "[N chars]" chip and images behind their "[Image N]" chip,
// each a link that opens it, as Textual's UserMessage shows them.
function userBlock(text: string, images: ImageChip[], pasted: string[], inner: number): Block {
  const body = { fg: colors.foreground }
  type Chip = { start: number; end: number; label: string; click: Click }
  const chips: Chip[] = []
  const taken = (start: number, end: number) => chips.some((chip) => start < chip.end && end > chip.start)
  for (const chunk of pasted) {
    const shown = [chunk, chunk.trim(), chunk.trimStart(), chunk.trimEnd()].find((candidate) => candidate && text.includes(candidate)) ?? ""
    if (!shown || (shown.length <= 100 && !/[\r\n]/.test(shown))) {
      continue
    }
    let start = text.indexOf(shown)
    while (start >= 0 && taken(start, start + shown.length)) {
      start = text.indexOf(shown, start + 1)
    }
    if (start >= 0) {
      chips.push({ start, end: start + shown.length, label: `[${grouped(shown.length)} chars]`, click: { kind: "paste", text: shown } })
    }
  }
  for (const match of text.matchAll(/\[Image (\d+)\]/g)) {
    const image = images.find((candidate) => candidate.number === match[1])
    const start = match.index ?? 0
    if (image !== undefined && !taken(start, start + match[0].length)) {
      chips.push({ start, end: start + match[0].length, label: match[0], click: { kind: "image", image } })
    }
  }
  chips.sort((a, b) => a.start - b.start)
  // Each chip gets a style object of its own, so its cells can be found again once wrapped.
  const styles = new Map<Style, Click>()
  const line: Row = []
  let cursor = 0
  for (const chip of chips) {
    if (chip.start > cursor) {
      line.push({ text: text.slice(cursor, chip.start), style: body })
    }
    const style: Style = { fg: colors.function, bold: true, underline: true }
    styles.set(style, chip.click)
    line.push({ text: chip.label, style })
    cursor = chip.end
  }
  if (cursor < text.length || !line.length) {
    line.push({ text: text.slice(cursor), style: body })
  }
  const lead = 3
  const spans: Span[] = []
  const rows = wrapText(line, inner - lead).map((wrapped, index): Row => {
    let at = lead
    for (const part of wrapped) {
      const click = styles.get(part.style)
      if (click !== undefined) {
        spans.push({ row: index, from: at, to: at + widthOf(part.text), click })
      }
      at += widthOf(part.text)
    }
    return [{ text: index === 0 ? ">  " : "   ", style: { fg: colors.accent, bold: true } }, ...wrapped]
  })
  return { rows, top: 1, bottom: 0, x: 0, spans }
}

// The subagents the transcript links to, for its spawn_agent rows (main sets it each frame).
let subagentOf: (call: ToolCall) => Subagent | null = () => null

function setSubagents(lookup_: (call: ToolCall) => Subagent | null) {
  subagentOf = lookup_
}

const SUBAGENT_STATUS: Record<string, string> = { completed: "done", running: "running" }

// A subagent's row: "Subagent ↳ label", its status from the child's own run, and a click opens it.
function subagentBlock(call: ToolCall, inner: number): Block {
  const sub = subagentOf(call)
  const shown = { ...call, label: "Subagent", detail: sub?.label || String(call.args.label ?? call.args.prompt ?? "") }
  if (sub !== null) {
    shown.status = lookup(SUBAGENT_STATUS, sub.status, "failed") as ToolCall["status"]
  }
  return { rows: wrapText(toolHeader(shown), inner), top: 1, bottom: 1, x: GUTTER, click: { kind: "subagent", call } }
}

const THOUGHT = "#5b9bd5"

// `color` faded toward `under` by `amount`, as Textual's opacity draws it.
function mixColor(color: string, under: string, amount: number) {
  const a = Number.parseInt(color.slice(1), 16)
  const b = Number.parseInt(under.slice(1), 16)
  const channel = (shift: number) => Math.round(((a >> shift) & 255) * (1 - amount) + ((b >> shift) & 255) * amount)
  return `#${((channel(16) << 16) | (channel(8) << 8) | channel(0)).toString(16).padStart(6, "0")}`
}

// A thought: its header line, and its markdown in the thinking tone. A live one shows its last
// twelve lines, as Textual's capped box follows the newest text; a finished one shows all of it.
function reasoningBlock(thought: Thought, width: number, now: number): Block {
  const done = !thought.live
  const label = done ? `Thought ${thoughtDuration(Math.max(0, thought.updated - thought.started))}` : "Thinking…"
  const [word, ...rest] = label.split(" ")
  const headColor = done ? mixColor(THOUGHT, colors.background, 0.15) : THOUGHT
  const rows: Row[] = [[{ text: word, style: { fg: headColor } }, { text: rest.length ? ` ${rest.join(" ")}` : "", style: { fg: headColor } }]]
  if (thought.expanded && thought.text.trim()) {
    const tone = done ? mixColor("#858585", colors.background, 0.15) : "#6e6e6e"
    let body: Row[] = renderMarkdown(thought.text, Math.max(1, width)).map((row): Row =>
      row.map((part) => ({ text: part.text, style: merge(part.style, part.style.bg ? { fg: colors.subtext } : { fg: tone, bold: false }) })),
    )
    if (!done && body.length > 12) {
      body = body.slice(-12)
    }
    rows.push(...body)
  }
  void now
  return { rows, top: 1, bottom: 1, x: GUTTER, click: { kind: "thought", thought } }
}

function thinkingRow(thinking: Thinking, now: number): Row {
  if (thinking.mode === "churning") {
    return [{ text: `${thinking.verb} ${Math.max(0, now - thinking.since).toFixed(1)}s`, style: { fg: literal.churning } }]
  }
  if (thinking.mode === "working") {
    const step = Math.floor(now / 0.12)
    const row: Row = [...("✻  Working")].map((ch, index) => ({
      text: ch,
      style: { fg: WORKING_COLORS[(index + step) % WORKING_COLORS.length], bold: true },
    }))
    if (thinking.detail) {
      row.push({ text: `  ·  ${thinking.detail}`, style: { fg: literal.statusText } })
    }
    return row
  }
  return [{ text: `✻  ${thinking.text}`, style: { fg: literal.statusText } }]
}

// One transcript item as rows, with its CSS margins.
function itemBlock(item: Item, width: number, now: number): Block | null {
  const inner = width - GUTTER
  switch (item.kind) {
    case "user":
      return userBlock(item.text, item.images ?? [], item.pasted ?? [], inner)
    case "notice":
      return { rows: wrapText([{ text: `  ${item.text}`, style: { fg: lookup(NOTICE, item.tone, NOTICE.info) } }], inner), top: 1, bottom: 0, x: GUTTER }
    case "thinking":
      return item.thinking.visible ? { rows: [cropRow(thinkingRow(item.thinking, now), Math.min(72 - GUTTER, inner))], top: 0, bottom: 0, x: GUTTER } : null
    case "tool": {
      const call = item.call
      if (call.name === "spawn_agent") {
        return subagentBlock(call, inner)
      }
      const rows = wrapText(toolHeader(call), inner)
      const live = call.status === "preparing" || call.status === "running"
      const tail = live ? [...call.tail, ...(call.partial.text ? [call.partial] : [])].slice(-6) : []
      if (tail.length) {
        // A fixed six-row window of what the command is printing, under its header.
        for (let index = 0; index < 6; index++) {
          const line = tail[index]
          rows.push(line ? cropRow([{ text: line.text, style: { fg: line.stream === "stderr" ? literal.failed : colors.muted } }], inner - 1) : [])
        }
      }
      if (call.expanded && !live && call.body !== null) {
        rows.push(...call.body.map(richRow))
      }
      return { rows, top: 1, bottom: 1, x: GUTTER, click: { kind: "tool", call } }
    }
    case "group":
    case "summary": {
      const head: Row =
        item.kind === "summary"
          ? [
              { text: item.verb, style: { fg: literal.summaryVerb, bold: true } },
              ...(item.duration ? [{ text: ` for ${item.duration}`, style: { fg: literal.summaryReason } }] : []),
            ]
          : groupHeading(item.calls, now)
      const rows = [cropRow(head, inner)]
      const thought = item.calls.find((call) => call.name === "thought" && call.detail)
      if (!item.expanded && item.kind === "summary" && thought !== undefined) {
        rows.push([{ text: plainThought(thought.detail, 96), style: { fg: colors.muted, italic: true } }])
      }
      const fold: Click = { kind: "fold", item }
      const clicks: Click[] = rows.map(() => fold)
      if (item.expanded) {
        // A finished call's row opens its details; the rest of the block folds it.
        nestedCallRows(item.calls).forEach((own, index) => {
          const call = item.calls[index]
          const lines = own.flatMap((row) => wrapText(row, inner))
          const opens = call.name !== "thought" && (call.status === "done" || call.status === "failed")
          rows.push(...lines)
          clicks.push(...lines.map((): Click => (opens ? { kind: "detail", call } : fold)))
        })
      }
      return { rows, top: 1, bottom: 1, x: GUTTER, click: fold, clicks }
    }
    case "assistant":
      return {
        rows: item.streaming ? wrapText([{ text: item.text || " ", style: { fg: colors.foreground } }], inner) : assistantRows(item.text, inner),
        top: 1,
        bottom: 1,
        x: GUTTER,
      }
    case "reasoning":
      return reasoningBlock(item.thought, inner, now)
    case "complete":
      return { rows: [cropRow([{ text: `✓  ${item.title}`, style: { fg: literal.processComplete } }], inner)], top: 0, bottom: 0, x: GUTTER }
    case "ui": {
      // The interface's rows, kept blank here; main draws the live card into them.
      const height = cardHeight(item.card, inner)
      return { rows: Array.from({ length: height }, (): Row => []), top: 1, bottom: 1, x: GUTTER, ui: item.card }
    }
    case "runSummary": {
      const content = width - 1 - 1 - 4
      const body: Row[] = [
        [{ text: `◆  ${item.label}  ·  ${item.event}`, style: { fg: "#c5a9e6", bold: true } }],
        ...wrapText([{ text: item.text, style: { fg: literal.runSummaryText } }], content),
      ]
      const bar = { text: "│", style: { fg: literal.runSummaryBorder } }
      const rows: Row[] = [[bar], ...body.map((row): Row => [bar, { text: "  ", style: {} }, ...row]), [bar]]
      return { rows, top: 2, bottom: 0, x: 1 }
    }
  }
}

// What a settled item's rows depend on, or null for an item that changes on its own (streaming
// text, a running tool, the thinking line, a live card). An item with the same key keeps its rows.
function blockKey(item: Item, width: number): string | null {
  const base = `${width}|${themeVersion()}`
  switch (item.kind) {
    case "user":
      return `${base}|${item.text.length}|${item.images?.length ?? 0}|${item.pasted?.length ?? 0}`
    case "notice":
      return `${base}|${item.text.length}`
    case "assistant":
      return item.streaming ? null : `${base}|${item.text.length}|${diagramsReady(item.text, width - GUTTER)}`
    case "tool": {
      const call = item.call
      if (call.name === "spawn_agent" || call.status === "preparing" || call.status === "running") return null
      return `${base}|${call.status}|${call.expanded}|${call.body === null ? -1 : call.body.length}|${call.result.length}|${call.duration ?? ""}`
    }
    case "summary":
      return `${base}|${item.expanded}|${item.calls.map((call) => `${call.status}${call.expanded ? 1 : 0}`).join("")}`
    case "reasoning":
      return item.thought.live ? null : `${base}|${item.thought.expanded}`
    case "complete":
    case "runSummary":
      return base
  }
  return null
}

// Rows of settled items, kept between frames: a frame lays them out without rendering them again,
// so scrolling a long transcript costs the same as a short one.
const blockCache = new WeakMap<Item, { key: string; block: Block | null }>()

function cachedBlock(item: Item, width: number, now: number) {
  const key = blockKey(item, width)
  if (key === null) {
    return itemBlock(item, width, now)
  }
  const found = blockCache.get(item)
  if (found !== undefined && found.key === key) {
    return found.block
  }
  const block = itemBlock(item, width, now)
  blockCache.set(item, { key, block })
  return block
}

function transcriptBlocks(entries: Entry[], width: number, now: number) {
  const blocks: Block[] = []
  for (const entry of entries) {
    const items = entry.kind === "process" ? entry.items : [entry]
    for (const item of items) {
      const block = cachedBlock(item, width, now)
      if (block) {
        blocks.push(block)
      }
    }
  }
  return blocks
}

// Lay blocks out top to bottom; neighbouring margins collapse to the larger, as Textual's do.
function layoutRows(blocks: Block[]) {
  const rows: Line[] = []
  let previousBottom = -1
  for (const block of blocks) {
    const gap = previousBottom < 0 ? block.top : Math.max(previousBottom, block.top)
    for (let index = 0; index < gap; index++) {
      rows.push({ x: 0, row: [] })
    }
    block.rows.forEach((row, index) => {
      const spans = block.spans?.filter((span) => span.row === index)
      rows.push({ x: block.x, row, click: block.clicks?.[index] ?? block.click, ui: block.ui, uiRow: block.ui ? index : undefined, spans: spans?.length ? spans : undefined })
    })
    previousBottom = block.bottom
  }
  return rows
}

function approvalHeaders(question: Question): Row[] {
  let [summary, ...detailLines] = question.question.split("\n")
  const detail = detailLines.join("\n")
  const sizeMatch = /\s*\(([\d,]+ bytes)\)\s*$/.exec(summary)
  if (sizeMatch) {
    summary = summary.slice(0, sizeMatch.index)
  }
  const tool = lookup(APPROVAL_TOOLS, question.tool, { label: "", title: "", prefix: "" })
  const presetTitle = tool.title
  const prefix = tool.prefix
  const quoted = /`([^`]*)`/.exec(summary)
  const subject = detail.trim().replace(/^`+|`+$/g, "") || (quoted ? quoted[1] : "")
  let title = presetTitle
  if (!title) {
    title = summary.replace(/`([^`]*)`/g, "").split(/\s+/).join(" ").trim().replace(" to ?", "?").replace(" ?", "?")
    title = title || "Allow this?"
  }
  const heading: Row = [{ text: ` ${title}`, style: { fg: literal.approvalHeading, bold: true } }]
  if (sizeMatch) {
    heading.push({ text: `  ${sizeMatch[1]}`, style: { fg: literal.approvalSize, bold: true } })
  }
  const headers: Row[] = [heading]
  if (subject) {
    subject.split("\n").forEach((line, index) => {
      headers.push([
        { text: " ┃ ", style: { fg: literal.approvalBorder } },
        { text: index === 0 ? prefix : " ".repeat(prefix.length), style: { fg: literal.approvalPrefix } },
        { text: line, style: { fg: literal.approvalSubject } },
      ])
    })
  }
  headers.push([])
  return headers
}

// Option-list lines wrapped to `width` like any text, each wrapped line keeping its choice, so a
// long question, command or choice reads in full instead of being cut.
function wrapOptionLines(lines: { row: Row; choice: number }[], width: number) {
  return lines.flatMap((line) => (line.row.length ? wrapText(line.row, Math.max(1, width)) : [[]]).map((row) => ({ row, choice: line.choice })))
}

// The approval card above the composer: its rows.
function approvalCard(question: Question) {
  const headers = approvalHeaders(question)
  const choices = question.choices.map((choice): Row => {
    const known = lookup(APPROVAL_CHOICES, choice, { color: literal.questionChoice, meaning: "" })
    const row: Row = [{ text: " ", style: {} }, { text: choice.padEnd(14), style: { fg: known.color, bold: true } }]
    if (known.meaning) {
      row.push({ text: known.meaning, style: { fg: literal.approvalSize } })
    }
    return row
  })
  const hint: Row = [{ text: " ↑↓ choose  ·  Enter confirm  ·  Esc deny", style: { fg: literal.menuHint } }]
  const label = lookup(APPROVAL_TOOLS, question.tool, { label: "", title: "", prefix: "" }).label || "Permission"
  return { headers, choices, hint, label }
}

function drawBorderBox(frame: Frame, x: number, y: number, width: number, height: number, color: string, title?: string, titleStyle?: Style, bg?: string) {
  const border = { fg: color, bg }
  let top: Row = [{ text: `╭${"─".repeat(width - 2)}╮`, style: border }]
  if (title) {
    top = [
      { text: "╭─", style: border },
      { text: ` ${title} `, style: { ...(titleStyle ?? border), bg } },
      { text: `${"─".repeat(Math.max(0, width - 5 - widthOf(title)))}╮`, style: border },
    ]
  }
  drawRow(frame, x, y, top, width)
  for (let row = 1; row < height - 1; row++) {
    drawRow(frame, x, y + row, [{ text: "│", style: border }], 1)
    drawRow(frame, x + width - 1, y + row, [{ text: "│", style: border }], 1)
  }
  drawRow(frame, x, y + height - 1, [{ text: `╰${"─".repeat(width - 2)}╯`, style: border }], width)
}

function contextPercent(state: AppState["state"]) {
  const m = state.metrics
  let utilization = m.utilization
  if (utilization === null && m.contextLimit) {
    if (m.contextLeft !== null) {
      utilization = 1 - m.contextLeft / m.contextLimit
    } else {
      const tokens = m.tokensUsed || m.cumulativeTokens || m.totalTokens
      utilization = tokens / m.contextLimit
    }
  }
  if (utilization === null) {
    return null
  }
  return Math.round(Math.max(0, Math.min(utilization, 1)) * 100)
}

function formatCost(amount: number) {
  if (amount <= 0) {
    return "$0.00"
  }
  if (amount >= 0.01) {
    const [whole, cents] = amount.toFixed(2).split(".")
    return `$${grouped(Number(whole))}.${cents}`
  }
  return `$${amount.toFixed(4)}`
}

function footerRow(state: AppState["state"], workspace: string, width: number): Row {
  const question = state.question
  const approvalShown = question !== null && question.kind === "approval"
  let hint = formatCost(state.metrics.sessionCost)
  if (question !== null) {
    hint = approvalShown ? "↵ approve   ↑↓ choose   esc deny" : "↵ answer   ↑↓ choose   esc cancel"
  }
  const percent = contextPercent(state)
  const label = percent !== null ? `${percent}% context` : "context unknown"
  const m = state.metrics
  const tokens = m.tokensUsed || m.totalTokens || m.cumulativeTokens
  const count = m.contextLimit !== null ? `${grouped(tokens)}/${grouped(m.contextLimit)}` : grouped(tokens)
  const separator = "   |   "
  const usage = (meter: boolean, withCount: boolean): Row => {
    const row: Row = [{ text: label, style: { fg: colors.foreground } }]
    if (meter && percent !== null) {
      const filled = Math.round((Math.max(0, Math.min(percent, 100)) * 18) / 100)
      const fill = percent >= 85 ? colors.keyword : percent >= 70 ? colors.number : colors.accent
      row.push(
        { text: separator, style: { fg: colors.edge } },
        { text: "█".repeat(filled), style: { fg: fill } },
        { text: "░".repeat(18 - filled), style: { fg: colors.mutedDim } },
        { text: ` ${count}`, style: { fg: colors.foreground } },
      )
    } else if (withCount && percent !== null) {
      row.push({ text: ` ${count}`, style: { fg: colors.foreground } })
    }
    return row
  }
  const available = Math.max(width - hint.length - 3, 1)
  let used = usage(true, true)
  if (rowWidth(used) > available) {
    used = usage(false, true)
  }
  if (rowWidth(used) > available) {
    used = usage(false, false)
  }
  const phaseNames: Record<string, string> = { thinking: "thinking", streaming: "streaming", tool: "tool", paused: "paused" }
  const phase = state.phase === "idle" ? "" : lookup(phaseNames, state.phase, "working")
  const phaseColor = lookup({ paused: colors.keyword, tool: colors.number, thinking: colors.function }, phase, colors.string)
  const phaseCost = phase ? phase.length + 3 : 0
  const remaining = available - rowWidth(used) - separator.length - phaseCost
  const prefix: Row = []
  if (phase && remaining >= 0) {
    prefix.push({ text: phase, style: { fg: phaseColor, bold: true } })
  }
  if (workspace && remaining >= 8) {
    if (prefix.length) {
      prefix.push({ text: separator, style: { fg: colors.edge } })
    }
    prefix.push({ text: workspace, style: { fg: colors.muted } })
  }
  const right: Row = [{ text: `   ${hint}`, style: { fg: colors.subtext } }]
  const tail: Row = prefix.length ? [{ text: separator, style: { fg: colors.edge } }, ...used, ...right] : [...used, ...right]
  const room = Math.max(0, width - rowWidth(tail))
  const head = cropRow(prefix, room)
  return [...head, { text: " ".repeat(room - rowWidth(head)), style: {} }, ...tail]
}

function topbarRow(model: string, width: number): Row {
  const name = width >= 48 ? model.split(":").slice(1).join(":") || model : model
  return name ? cropRow([{ text: name, style: { fg: colors.accent, bold: true } }], width >= 60 ? width - 20 : Math.floor(width / 2)) : []
}

// Option rows in a menu box: padding, a highlighted row on the overlay color, and a scrollbar
// when they overflow. Returns the rows' screen positions for clicks.
// Textual's vertical scrollbar (ScrollBarRender.render_bar): the thumb is placed in eighths of a
// cell, with partial blocks at its two ends.
const BARS = ["▁", "▂", "▃", "▄", "▅", "▆", "▇", " "]

function scrollbar(frame: Frame, x: number, y: number, size: number, virtualSize: number, position: number, back: string, bar: string) {
  const cells = Array.from({ length: size }, () => ({ char: " ", fg: back, bg: back }))
  if (size && virtualSize && size !== virtualSize) {
    const thumb = Math.max(1, size / (virtualSize / size))
    const at = (size - thumb) * (position / (virtualSize - size))
    const start = Math.floor(at * BARS.length)
    const end = start + Math.ceil(thumb * BARS.length)
    const startIndex = Math.floor(Math.max(0, start) / BARS.length)
    const startBar = Math.max(0, start) % BARS.length
    const endIndex = Math.floor(Math.max(0, end) / BARS.length)
    const endBar = Math.max(0, end) % BARS.length
    for (let index = startIndex; index < Math.min(endIndex, size); index++) {
      cells[index] = { char: " ", fg: back, bg: bar }
    }
    if (startIndex < size && BARS[BARS.length - 1 - startBar] !== " ") {
      cells[startIndex] = { char: BARS[BARS.length - 1 - startBar], fg: bar, bg: back }
    }
    if (endIndex < size && BARS[BARS.length - 1 - endBar] !== " ") {
      cells[endIndex] = { char: BARS[BARS.length - 1 - endBar], fg: back, bg: bar }
    }
  }
  cells.forEach((cell, row) => {
    text(frame, x, y + row, cell.char, { fg: cell.fg as Color, bg: cell.bg as Color })
  })
}

function drawOptions(
  frame: Frame,
  box: { x: number; y: number; columns: number; rows: number },
  lines: { row: Row; choice: number }[],
  selected: number,
  surface: string,
  rowPad: number,
  offset: number,
  boldHighlight: boolean,
) {
  const width = box.columns
  const visible = lines.slice(offset, offset + box.rows)
  const scrollable = lines.length > box.rows
  const columns = scrollable ? width - 1 : width
  const hits: { y: number; choice: number }[] = []
  visible.forEach((line, index) => {
    const y = box.y + index
    const highlight = line.choice >= 0 && line.choice === selected
    const bg = highlight ? colors.overlay : surface
    paint(frame, { x: box.x, y, columns, rows: 1 }, { bg: bg as Color })
    const row = line.row.map((part) => ({ text: part.text, style: { ...part.style, bg: part.style.bg ?? bg, bold: part.style.bold || (highlight && boldHighlight) || undefined } }))
    drawRow(frame, box.x + rowPad, y, cropRow(row, columns - rowPad * 2), columns - rowPad * 2)
    if (line.choice >= 0) {
      hits.push({ y, choice: line.choice })
    }
  })
  if (scrollable) {
    scrollbar(frame, box.x + width - 1, box.y, box.rows, lines.length, offset, surface, colors.accent)
  }
  return hits
}

// The banner's hint line, with its first ctrl+key chord in bold (BannerOverlay._hint_markup).
function bannerHint(hint: string): Row {
  const style = { fg: colors.foreground, bg: colors.overlay }
  const index = hint.toLowerCase().indexOf("ctrl+")
  if (index < 0) {
    return [{ text: hint, style }]
  }
  let end = index + 5
  while (end < hint.length && /[A-Za-z0-9]/.test(hint[end])) {
    end++
  }
  return [
    { text: hint.slice(0, index), style },
    { text: hint.slice(index, end), style: { ...style, bold: true } },
    { text: hint.slice(end), style },
  ]
}

// Draw the whole screen. Returns where the composer's field is, for the textarea, and what
// the mouse can press.
function draw(frame: Frame, model: ViewModel) {
  const { state } = model
  const W = frame.rect.columns
  const H = frame.rect.rows
  const inner = W - PAGE * 2
  paint(frame, frame.rect, { bg: colors.background })
  const hits: Hit[] = []

  // Top bar: row 1, the branch on the left; on the right the live background tasks and the
  // session's artifacts (from 60 columns), then the model. Each opens what it names.
  const name = topbarRow(state.model, inner)
  const model_: Row = []
  const labels: { kind: Hit["kind"]; text: string }[] = []
  if (inner >= 60 && state.tasks > 0) {
    labels.push({ kind: "tasks", text: `${state.tasks} ${state.tasks === 1 ? "Background task" : "Background tasks"}` })
  }
  if (inner >= 60 && state.artifacts.size > 0) {
    labels.push({ kind: "artifacts", text: `${state.artifacts.size} ${state.artifacts.size === 1 ? "artifact" : "artifacts"}` })
  }
  for (const label of labels) {
    model_.push({ text: label.text, style: { fg: colors.muted } }, { text: "    ", style: {} })
  }
  if (!name.length && model_.length) {
    model_.pop()
  }
  model_.push(...name)
  rightAlign(frame, W - PAGE, 1, model_)
  let at = W - PAGE - rowWidth(model_)
  for (const label of labels) {
    hits.push({ kind: label.kind, y: 1, x: at, columns: widthOf(label.text), choice: -1 })
    at += widthOf(label.text) + 4
  }
  if (name.length) {
    hits.push({ kind: "model", y: 1, x: W - PAGE - rowWidth(name), columns: rowWidth(name), choice: -1 })
  }
  const child = model.child ?? null
  if (child !== null) {
    drawRow(frame, PAGE, 1, cropRow([{ text: child.label, style: { fg: colors.foreground, bold: true } }], Math.max(1, inner - rowWidth(model_))), inner)
    child.heading.slice(0, 2).forEach((line, index) => {
      drawRow(frame, PAGE + GUTTER, 2 + index, cropRow([{ text: line, style: { fg: "#a2adb8" } }], inner - GUTTER), inner - GUTTER)
    })
  } else if (model.branch) {
    const branch: Row = [{ text: "⎇ ", style: { fg: colors.number, bold: true } }, { text: model.branch, style: { fg: colors.foreground } }]
    if (model.dirty) {
      branch.push({ text: " *", style: { fg: colors.number, bold: true } })
    }
    drawRow(frame, PAGE, 1, cropRow(branch, Math.max(1, inner - rowWidth(model_))), inner)
  }

  // Bottom up, in Textual's order: footer, composer, approval card, queued row, banner, menu.
  const footerY = H - 1
  drawRow(frame, PAGE, footerY, footerRow(state, model.workspace, inner), inner)
  if (state.question === null && Object.keys(state.modelCosts).length) {
    // The cost, the footer's last figure, opens the spend by model.
    const cost = formatCost(state.metrics.sessionCost)
    hits.push({ kind: "cost", y: footerY, x: PAGE + inner - widthOf(cost), columns: widthOf(cost), choice: -1 })
  }
  const composerRows = Math.max(1, Math.min(10, model.composerRows))
  let composerTop = H - 2 - (composerRows + 2)
  if (child !== null) {
    drawRow(frame, PAGE + GUTTER, H - 2, [{ text: child.hint, style: { fg: "#737373" } }], inner - GUTTER)
    composerTop = child.composer ? H - 3 - (composerRows + 2) : H - 2
  }
  if (child === null || child.composer) {
    drawBorderBox(frame, PAGE, composerTop, inner, composerRows + 2, colors.panelEdgeFocus)
  }
  let bottom = composerTop

  const question = state.question
  if (question !== null && question.kind === "approval") {
    const card = approvalCard(question)
    const lines = wrapOptionLines([
      ...card.headers.map((row) => ({ row: [{ text: "", style: { fg: literal.menuPadding } }, ...row], choice: -1 })),
      ...card.choices.map((row, index) => ({ row, choice: index })),
      { row: card.hint, choice: -1 },
    ], inner - 5)
    const height = Math.min(lines.length + 2, 16)
    const top = bottom - height
    drawBorderBox(frame, PAGE, top, inner, height, literal.approvalBorder, card.label, { fg: literal.approvalTitle, bold: true })
    const box = { x: PAGE + 2, y: top + 1, columns: inner - 4, rows: height - 2 }
    // A long request scrolls inside the card, keeping the highlighted choice in view.
    const at = lines.findIndex((line) => line.choice === question.selected)
    const offset = Math.max(0, Math.min(lines.length - box.rows, at - box.rows + 2))
    for (const hit of drawOptions(frame, box, lines, question.selected, colors.background, 1, offset, false)) {
      hits.push({ kind: "approval", y: hit.y, x: box.x, columns: box.columns, choice: hit.choice })
    }
    bottom = top
  }

  if (model.queued.length) {
    const y = bottom - 1
    const count = model.queued.length > 1 ? ` (${model.queued.length})` : ""
    const preview = model.queued[0].split(/\r?\n/).join(" ")
    const send = { label: "Send now", width: 10 }
    const edit = { label: "Edit", width: 9 }
    const textWidth = inner - send.width - edit.width
    drawRow(frame, PAGE, y, cropRow([{ text: `Queued${count}: ${preview}`, style: { fg: colors.muted } }], textWidth, false), textWidth)
    let x = PAGE + textWidth
    for (const button of [send, edit]) {
      const left = Math.floor((button.width - widthOf(button.label)) / 2)
      drawRow(frame, x + left, y, [{ text: button.label, style: { fg: colors.accent, bold: true } }], button.width - left)
      hits.push({ kind: button === send ? "send-now" : "edit-queued", y, x, columns: button.width, choice: -1 })
      x += button.width
    }
    bottom = y
  }

  if (state.banner !== null && state.banner.until > model.now) {
    const top = bottom - 1 - 4
    paint(frame, { x: PAGE, y: top, columns: inner, rows: 4 }, { bg: colors.overlay })
    for (let row = 0; row < 4; row++) {
      drawRow(frame, PAGE, top + row, [{ text: "█", style: { fg: colors.string, bg: colors.overlay } }], 1)
    }
    drawRow(frame, PAGE + 3, top + 1, [{ text: state.banner.title, style: { fg: colors.string, bold: true, bg: colors.overlay } }], inner - 5)
    drawRow(frame, PAGE + 3, top + 2, bannerHint(state.banner.hint), inner - 5)
    bottom = top
  }

  const menu = model.menu
  let menuBox: { rows: number } | null = null
  if (menu !== null) {
    const files = menu.kind === "files"
    const lines = wrapOptionLines([
      ...menu.headers.map((row) => ({ row, choice: -1 })),
      ...menu.choices.map((row, index) => ({ row, choice: index })),
      { row: menu.hint, choice: -1 },
    ], inner - 5 - (files ? 2 : 0))
    const visible = Math.min(lines.length, 9)
    const height = visible + 3
    const top = bottom - height - (files ? 1 : 0)
    paint(frame, { x: PAGE, y: top, columns: inner, rows: height }, { bg: colors.surface })
    drawBorderBox(frame, PAGE, top, inner, height, colors.edge, undefined, undefined, colors.surface)
    const box = { x: PAGE + 2, y: top + 2, columns: inner - 4, rows: visible }
    // Keep the highlighted row in view, as the option list scrolls to it.
    const at = Math.max(0, lines.findIndex((line) => line.choice === menu.selected))
    if (at < menu.offset) {
      menu.offset = at
    } else if (at >= menu.offset + visible) {
      menu.offset = at - visible + 1
    }
    menu.offset = Math.max(0, Math.min(menu.offset, lines.length - visible))
    for (const hit of drawOptions(frame, box, lines, menu.selected, colors.surface, files ? 1 : 0, menu.offset, true)) {
      hits.push({ kind: "menu", y: hit.y, x: box.x, columns: box.columns, choice: hit.choice })
    }
    menuBox = { rows: visible }
    bottom = top
  }

  // Transcript: rows 2 to the top of whatever sits above the composer, less one row of padding.
  const transcriptTop = child !== null ? 4 : 2
  const transcriptHeight = Math.max(0, bottom - 1 - transcriptTop)
  let lines: Line[]
  if (state.entries.length === 0) {
    lines = welcomeRows(model, inner, transcriptHeight)
  } else {
    lines = layoutRows(transcriptBlocks(state.entries, inner, model.now))
  }
  const maxScroll = Math.max(0, lines.length - transcriptHeight)
  let fromBottom = model.scroll
  if (fromBottom > 0 && model.lastMax >= 0 && maxScroll !== model.lastMax) {
    // What changed is below the reader (the run's newest lines): keep their lines where they are.
    fromBottom = Math.max(1, fromBottom + maxScroll - model.lastMax)
  }
  let offset = Math.max(0, maxScroll - Math.min(fromBottom, maxScroll))
  const reveal = model.reveal
  if (reveal !== null) {
    const first = lines.findIndex((line) => line.ui === reveal)
    if (first >= 0) {
      const last = first + Math.max(0, lines.filter((line) => line.ui === reveal).length - 1)
      if (first < offset || last >= offset + transcriptHeight) {
        offset = Math.max(0, Math.min(maxScroll, first - 1))
      }
    }
  }
  for (let row = 0; row < transcriptHeight && offset + row < lines.length; row++) {
    const line = lines[offset + row]
    const range = model.selection ? selectedColumns(model.selection, offset + row) : null
    const drawn = range === null ? line.row : highlightRow(line.row, Math.max(0, range[0] - line.x), range[1] - line.x)
    drawRow(frame, PAGE + line.x, transcriptTop + row, drawn, inner - line.x)
    for (const span of line.spans ?? []) {
      hits.push({ kind: "transcript", y: transcriptTop + row, x: PAGE + line.x + span.from, columns: span.to - span.from, choice: -1, click: span.click, left: PAGE + line.x })
    }
    if (line.click) {
      hits.push({ kind: "transcript", y: transcriptTop + row, x: PAGE, columns: inner, choice: -1, click: line.click, left: PAGE + line.x })
    }
  }
  // Where each show_ui card lands, for the ones with any row in view.
  const cards: Placement[] = []
  lines.forEach((line, index) => {
    if (line.ui === undefined || line.uiRow !== 0) {
      return
    }
    const height = lines.slice(index).findIndex((next, at) => at > 0 && (next.ui !== line.ui || next.uiRow === 0))
    const rows = height < 0 ? lines.length - index : height
    const y = transcriptTop + index - offset
    if (y + rows > transcriptTop && y < transcriptTop + transcriptHeight) {
      cards.push({
        card: line.ui,
        rect: { x: PAGE + line.x, y, columns: inner - line.x, rows },
        clip: { top: transcriptTop, bottom: transcriptTop + transcriptHeight },
      })
    }
  })

  return {
    field: { x: PAGE + 3, y: composerTop + 1, columns: inner - 6, rows: composerRows },
    hits,
    cards,
    menuRows: menuBox?.rows ?? 0,
    maxScroll,
    scroll: maxScroll - offset,
    transcriptHeight,
    // Where the transcript is, for the mouse to select its text.
    transcript: { top: transcriptTop, left: PAGE, offset, lines },
  }
}

export { diagramDrawn, draw, formatCost, richRow, selectionText, setDiagrams, setSubagents }
export type { Click, Hit, Recent, Selection, ViewModel }
