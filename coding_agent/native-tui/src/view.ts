// Draw the whole screen from state, at the cells the Textual interface uses:
// coding_agent/tui/theme.toml's layout (page inset 3, gutter 3, one blank row
// between blocks), chrome.py's top bar and footer, welcome.py's start card,
// composer.py's approval card, and the transcript rows of process.py,
// tool_views.py and transcript.py.

import { type Frame, paint, text, widthOf } from "tui"

import type { Welcome } from "./api.ts"
import { renderMarkdown } from "./markdown.ts"
import { APPROVAL_CHOICES, APPROVAL_TOOLS, colors, literal, SHIMMER_COLORS, WORKING_COLORS } from "./palette.ts"
import { grouped } from "./state.ts"
import type { AppState, Entry, Item, Question, Thinking, ToolCall } from "./state.ts"
import { cropRow, lookup, rowWidth, wrapText } from "./text.ts"
import type { Row, Style } from "./text.ts"

const PAGE = 3
const GUTTER = 3
const BG = colors.background

type Block = { rows: Row[]; top: number; bottom: number; x: number }

type Recent = { title: string; age: string }

type ViewModel = {
  state: AppState["state"]
  workspace: string
  welcome: Welcome | null
  recent: Recent[]
  tipIndex: number
  scroll: number
  composerRows: number
  now: number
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
    bg: (style.bg ?? BG) as `#${string}`,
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
function welcomeRows(model: ViewModel, width: number, height: number) {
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
    let body: Row[]
    if (sideBySide) {
      identity.push(...contextChips(welcome, agentsMd, artWidth))
      body = []
      const rows = Math.max(identity.length, recent.length)
      for (let index = 0; index < rows; index++) {
        const left = identity[index] ?? []
        const right = recent[index] ?? []
        body.push([...left, { text: " ".repeat(Math.max(0, artWidth - rowWidth(left)) + 3), style: { fg: colors.muted } }, ...right])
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
      rows.push(padded(row))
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
  if (chosen === null) {
    return [...gradient(art), ...contextChips(welcome, agentsMd, width)]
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
  return rows
}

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

function headerTarget(summary: string) {
  const textValue = summary.split(/\s+/).join(" ").trim()
  if (!textValue) {
    return ""
  }
  const space = textValue.indexOf(" ")
  const head = space < 0 ? textValue : textValue.slice(0, space)
  const rest = space < 0 ? "" : textValue.slice(space + 1)
  if (head.includes("/") || head.startsWith("~") || head.startsWith(".")) {
    const leaf = head.replace(/\\/g, "/").replace(/\/+$/, "").split("/").pop()?.trim() ?? ""
    if (leaf) {
      return rest ? `${leaf} ${rest}`.trim() : leaf
    }
  }
  return textValue
}

const TOOL_LABELS: Record<string, string> = {
  bash: "Bash",
  search: "Search",
  web_search: "Web Search",
  write_file: "Write",
  generate_image: "Image",
  patch: "Update",
  read_file: "Read",
  save_artifact: "Save Artifact",
}

function toolLabel(name: string) {
  return lookup(TOOL_LABELS, name, "") || name.replace(/_/g, " ").replace(/\b\w/g, (ch) => ch.toUpperCase()).replace(/\B\w+/g, (word) => word.toLowerCase())
}

function compactJson(args: Record<string, unknown>) {
  return Object.keys(args).length ? JSON.stringify(args) : ""
}

function toolDetail(call: ToolCall) {
  const args = call.args
  if (call.name === "bash") {
    return String(args.command ?? call.raw)
  }
  if (call.name === "search" || call.name === "web_search") {
    return String(args.query ?? args.pattern ?? compactJson(args))
  }
  if (["write_file", "generate_image", "read_file", "save_artifact", "patch"].includes(call.name)) {
    const path = String(args.path ?? "")
    if (path) {
      return path
    }
  }
  return compactJson(args) || call.raw
}

function clip(value: string, limit: number) {
  return value.length <= limit ? value : `${value.slice(0, limit)}…`
}

function toolHeader(call: ToolCall): Row {
  const color = lookup({ preparing: literal.toolLive, running: literal.toolLive, done: literal.toolDone, failed: literal.failed }, call.status, literal.toolTarget)
  const row: Row = [{ text: toolLabel(call.name), style: { fg: color, bold: true } }]
  const target = headerTarget(clip(toolDetail(call), 140))
  if (target) {
    row.push({ text: ` ${target}`, style: { fg: literal.toolTarget } })
  }
  return row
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

function nestedRows(calls: ToolCall[]) {
  return calls.map((call, index): Row => {
    const last = index === calls.length - 1
    const color = call.status === "failed" ? colors.keyword : call.status === "done" ? colors.subtext : literal.toolLive
    const row: Row = [
      { text: last ? "└" : "├", style: { fg: colors.muted } },
      { text: " ", style: {} },
      { text: toolLabel(call.name), style: { fg: color } },
    ]
    const target = headerTarget(clip(toolDetail(call), 300))
    if (target) {
      row.push({ text: ` ${target}`, style: { fg: colors.muted } })
    }
    return row
  })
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
    case "user": {
      const lines = wrapText([{ text: item.text, style: { fg: colors.foreground } }], inner)
      const rows = lines.map((line, index): Row => [
        { text: index === 0 ? ">  " : "   ", style: { fg: colors.accent, bold: true } },
        ...line,
      ])
      return { rows, top: 1, bottom: 0, x: 0 }
    }
    case "notice":
      return { rows: wrapText([{ text: `  ${item.text}`, style: { fg: lookup(NOTICE, item.tone, NOTICE.info) } }], inner), top: 1, bottom: 0, x: GUTTER }
    case "thinking":
      return item.thinking.visible ? { rows: [cropRow(thinkingRow(item.thinking, now), Math.min(72 - GUTTER, inner))], top: 0, bottom: 0, x: GUTTER } : null
    case "tool": {
      const rows = wrapText(toolHeader(item.call), inner)
      return { rows, top: 1, bottom: 1, x: GUTTER }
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
      if (item.expanded) {
        rows.push(...nestedRows(item.calls).map((row) => cropRow(row, inner)))
      }
      return { rows, top: 1, bottom: 1, x: GUTTER }
    }
    case "assistant":
      return {
        rows: item.streaming ? wrapText([{ text: item.text || " ", style: { fg: colors.foreground } }], inner) : renderMarkdown(item.text || " ", inner),
        top: 1,
        bottom: 1,
        x: GUTTER,
      }
    case "complete":
      return { rows: [cropRow([{ text: `✓  ${item.title}`, style: { fg: literal.processComplete } }], inner)], top: 0, bottom: 0, x: GUTTER }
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

function transcriptBlocks(entries: Entry[], width: number, now: number) {
  const blocks: Block[] = []
  for (const entry of entries) {
    const items = entry.kind === "process" ? entry.items : [entry]
    for (const item of items) {
      const block = itemBlock(item, width, now)
      if (block) {
        blocks.push(block)
      }
    }
  }
  return blocks
}

// Lay blocks out top to bottom; neighbouring margins collapse to the larger, as Textual's do.
function layoutRows(blocks: Block[]) {
  const rows: { x: number; row: Row }[] = []
  let previousBottom = -1
  for (const block of blocks) {
    const gap = previousBottom < 0 ? block.top : Math.max(previousBottom, block.top)
    for (let index = 0; index < gap; index++) {
      rows.push({ x: 0, row: [] })
    }
    for (const row of block.rows) {
      rows.push({ x: block.x, row })
    }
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

// The approval card (or question menu) above the composer: its rows and the selected row.
function questionMenu(question: Question) {
  if (question.kind === "approval") {
    const headers = approvalHeaders(question)
    const choices = question.choices.map((choice): Row => {
      const known = lookup(APPROVAL_CHOICES, choice, { color: literal.questionChoice, meaning: "" })
      const color = known.color
      const meaning = known.meaning
      const row: Row = [{ text: " ", style: {} }, { text: choice.padEnd(14), style: { fg: color, bold: true } }]
      if (meaning) {
        row.push({ text: meaning, style: { fg: literal.approvalSize } })
      }
      return row
    })
    const hint: Row = [{ text: " ↑↓ choose  ·  Enter confirm  ·  Esc deny", style: { fg: literal.menuHint } }]
    const label = lookup(APPROVAL_TOOLS, question.tool, { label: "", title: "", prefix: "" }).label || "Permission"
    return { headers, choices, hint, label, approval: true }
  }
  const headers: Row[] = [[{ text: `?  ${question.question}`, style: { fg: literal.questionHeading, bold: true } }]]
  const choices = question.choices.map((choice, index): Row => {
    const row: Row = [{ text: `   ${index + 1}. ${choice}`, style: { fg: literal.questionChoice } }]
    const description = lookup(question.descriptions, choice, "")
    if (description) {
      row.push({ text: `  — ${description}`, style: { fg: literal.questionDescription } })
    }
    return row
  })
  const hint: Row = [
    {
      text: question.choices.length ? "   ↑/↓ select  ·  Enter choose  ·  type a custom answer" : "   Type an answer  ·  Enter submit",
      style: { fg: literal.menuHint },
    },
  ]
  return { headers, choices, hint, label: "", approval: false }
}

function drawBorderBox(frame: Frame, x: number, y: number, width: number, height: number, color: string, title?: string, titleStyle?: Style) {
  const border = { fg: color }
  let top: Row = [{ text: `╭${"─".repeat(width - 2)}╮`, style: border }]
  if (title) {
    top = [
      { text: "╭─", style: border },
      { text: ` ${title} `, style: titleStyle ?? border },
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
    return `$${amount.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`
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

// Draw the whole screen. Returns where the composer's field is, for the textarea.
function draw(frame: Frame, model: ViewModel) {
  const { state } = model
  const W = frame.rect.columns
  const H = frame.rect.rows
  const inner = W - PAGE * 2
  paint(frame, frame.rect, { bg: BG })

  // Top bar: row 1, the model on the right.
  rightAlign(frame, W - PAGE, 1, topbarRow(state.model, inner))

  // Bottom up: footer, composer, approval card, banner.
  const footerY = H - 1
  drawRow(frame, PAGE, footerY, footerRow(state, model.workspace, inner), inner)
  const composerRows = Math.max(1, Math.min(10, model.composerRows))
  const composerTop = H - 2 - (composerRows + 2)
  drawBorderBox(frame, PAGE, composerTop, inner, composerRows + 2, colors.panelEdgeFocus)
  let bottom = composerTop
  let menu: { y: number; choices: number } | null = null
  if (state.question !== null) {
    const built = questionMenu(state.question)
    const rows = built.headers.length + built.choices.length + 1
    const height = Math.min(rows + 2, built.approval ? 16 : 14)
    const top = bottom - height - (built.approval ? 0 : 1)
    const color = built.approval ? literal.approvalBorder : colors.edge
    if (!built.approval) {
      paint(frame, { x: PAGE, y: top, columns: inner, rows: height }, { bg: colors.surface })
    }
    drawBorderBox(frame, PAGE, top, inner, height, color, built.label || undefined, { fg: literal.approvalTitle, bold: true })
    const optionX = PAGE + 2
    const optionWidth = inner - 4
    const surface = built.approval ? BG : colors.surface
    let y = top + 1
    const line = (row: Row, highlight: boolean, padStyle: Style) => {
      const bg = highlight ? colors.overlay : surface
      drawRow(frame, optionX, y, [{ text: " ", style: { ...padStyle, bg } }, ...row.map((part) => ({ text: part.text, style: { ...part.style, bg } }))], optionWidth)
      if (highlight) {
        const used = 1 + rowWidth(row)
        paint(frame, { x: optionX + used, y, columns: Math.max(0, optionWidth - used), rows: 1 }, { bg })
      }
      y++
    }
    for (const header of built.headers) {
      line(header, false, { fg: literal.menuPadding })
    }
    menu = { y, choices: built.choices.length }
    built.choices.forEach((choice, index) => line(choice, index === state.question!.selected, { fg: colors.foreground }))
    line(built.hint, false, { fg: literal.menuPadding })
    bottom = top
  }
  if (state.banner !== null && state.banner.until > model.now) {
    const top = bottom - 1 - 4
    paint(frame, { x: PAGE, y: top, columns: inner, rows: 4 }, { bg: colors.overlay })
    for (let row = 0; row < 4; row++) {
      drawRow(frame, PAGE, top + row, [{ text: "█", style: { fg: colors.string, bg: colors.overlay } }], 1)
    }
    drawRow(frame, PAGE + 3, top + 1, [{ text: state.banner.title, style: { fg: colors.string, bold: true, bg: colors.overlay } }], inner - 5)
    drawRow(frame, PAGE + 3, top + 2, [{ text: state.banner.hint, style: { fg: colors.foreground, bg: colors.overlay } }], inner - 5)
    bottom = top
  }

  // Transcript: rows 2 to the top of whatever sits above the composer, less one row of padding.
  const transcriptTop = 2
  const transcriptHeight = Math.max(0, bottom - 1 - transcriptTop)
  let lines: { x: number; row: Row }[]
  if (state.entries.length === 0) {
    lines = welcomeRows(model, inner, transcriptHeight).map((row) => ({ x: 0, row }))
  } else {
    lines = layoutRows(transcriptBlocks(state.entries, inner, model.now))
  }
  const maxScroll = Math.max(0, lines.length - transcriptHeight)
  const offset = Math.max(0, maxScroll - Math.min(model.scroll, maxScroll))
  for (let row = 0; row < transcriptHeight && offset + row < lines.length; row++) {
    const line = lines[offset + row]
    drawRow(frame, PAGE + line.x, transcriptTop + row, line.row, inner - line.x)
  }

  return {
    field: { x: PAGE + 3, y: composerTop + 1, columns: inner - 6, rows: composerRows },
    menu,
    maxScroll,
    transcriptHeight,
  }
}

export { draw, formatCost, toolLabel }
export type { Recent, ViewModel }

