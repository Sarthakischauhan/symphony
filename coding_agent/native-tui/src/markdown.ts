// Assistant Markdown, rendered the way the Textual interface's Rich Markdown
// does with Symphony's theme (coding_agent/tui/theme.py markdown_styles):
// one blank row between top-level blocks, `•` bullets, centered h1, fenced
// code highlighted with a one-cell padding, and `▌` quotes.

import { highlight } from "./highlight.ts"
import { colors } from "./palette.ts"
import { centerRow, lookup, merge, padRow, wrapText } from "./text.ts"
import type { Row, Style } from "./text.ts"

type Block =
  | { kind: "paragraph"; text: string }
  | { kind: "heading"; level: number; text: string }
  | { kind: "code"; lang: string; text: string }
  | { kind: "quote"; blocks: Block[] }
  | { kind: "list"; ordered: boolean; start: number; items: Block[][] }
  | { kind: "hr" }
  | { kind: "table"; header: string[]; rows: string[][] }

const STYLES: Record<string, Style> = {
  paragraph: { fg: colors.foreground },
  h1: { fg: colors.foreground, bold: true },
  h2: { fg: colors.attribute, bold: true },
  h3: { fg: colors.tag, bold: true },
  h4: { fg: colors.subtext, italic: true },
  h5: { fg: colors.comment, italic: true },
  h6: { fg: colors.comment, dim: true },
  quote: { fg: colors.string },
  bullet: { fg: colors.function, bold: true },
  number: { fg: colors.function },
  code: { fg: colors.tag, bold: true },
  link: { fg: colors.attribute, underline: true },
  tableBorder: { fg: colors.punctuation },
  tableHeader: { fg: colors.attribute, bold: true },
  codeFill: { fg: colors.foreground, bg: colors.background },
}

const FENCE = /^ {0,3}(`{3,}|~{3,})\s*([^`\s]*)[^`]*$/
const HEADING = /^ {0,3}(#{1,6})(?:\s+(.*?))?\s*#*\s*$/
const HR = /^ {0,3}([-*_])(?:\s*\1){2,}\s*$/
const BULLET = /^( {0,3})([-*+])(\s+)(.*)$/
const ORDERED = /^( {0,3})(\d{1,9})([.)])(\s+)(.*)$/
const QUOTE = /^ {0,3}>\s?(.*)$/
const TABLE_DIVIDER = /^\s*\|?\s*:?-{1,}:?\s*(\|\s*:?-{1,}:?\s*)*\|?\s*$/

function parse(source: string) {
  return parseLines(source.replace(/\r\n?/g, "\n").split("\n"))
}

function parseLines(lines: string[]) {
  const blocks: Block[] = []
  let i = 0
  while (i < lines.length) {
    const line = lines[i]
    if (!line.trim()) {
      i++
      continue
    }
    const fence = FENCE.exec(line)
    if (fence) {
      const marker = fence[1]
      const body: string[] = []
      i++
      while (i < lines.length && !lines[i].trim().startsWith(marker)) {
        body.push(lines[i])
        i++
      }
      i++
      blocks.push({ kind: "code", lang: fence[2] || "text", text: body.join("\n") })
      continue
    }
    const heading = HEADING.exec(line)
    if (heading) {
      blocks.push({ kind: "heading", level: heading[1].length, text: heading[2] ?? "" })
      i++
      continue
    }
    if (HR.test(line)) {
      blocks.push({ kind: "hr" })
      i++
      continue
    }
    if (QUOTE.test(line)) {
      const body: string[] = []
      while (i < lines.length && lines[i].trim() && QUOTE.test(lines[i])) {
        body.push(QUOTE.exec(lines[i])![1])
        i++
      }
      blocks.push({ kind: "quote", blocks: parseLines(body) })
      continue
    }
    if (BULLET.test(line) || ORDERED.test(line)) {
      const [list, next] = parseList(lines, i)
      blocks.push(list)
      i = next
      continue
    }
    if (line.includes("|") && i + 1 < lines.length && TABLE_DIVIDER.test(lines[i + 1]) && lines[i + 1].includes("-")) {
      const header = cellsOf(line)
      const rows: string[][] = []
      i += 2
      while (i < lines.length && lines[i].trim() && lines[i].includes("|")) {
        rows.push(cellsOf(lines[i]))
        i++
      }
      blocks.push({ kind: "table", header, rows })
      continue
    }
    const body: string[] = []
    while (
      i < lines.length &&
      lines[i].trim() &&
      !FENCE.test(lines[i]) &&
      !HEADING.test(lines[i]) &&
      !QUOTE.test(lines[i]) &&
      !(body.length && (BULLET.test(lines[i]) || ORDERED.test(lines[i]) || HR.test(lines[i])))
    ) {
      body.push(lines[i].trim())
      i++
    }
    blocks.push({ kind: "paragraph", text: body.join("\n") })
  }
  return blocks
}

function cellsOf(line: string) {
  let text = line.trim()
  if (text.startsWith("|")) {
    text = text.slice(1)
  }
  if (text.endsWith("|")) {
    text = text.slice(0, -1)
  }
  return text.split("|").map((cell) => cell.trim())
}

function parseList(lines: string[], start: number): [Block, number] {
  const first = BULLET.exec(lines[start])
  const ordered = first === null
  const firstOrdered = ORDERED.exec(lines[start])
  const indent = (first ? first[1] : firstOrdered![1]).length
  const items: string[][] = []
  let i = start
  let contentIndent = 0
  while (i < lines.length) {
    const line = lines[i]
    const bullet = BULLET.exec(line)
    const number = ORDERED.exec(line)
    const marker = ordered ? number : bullet
    if (marker && marker[1].length === indent) {
      const pad = ordered ? number![1].length + number![2].length + 1 + number![4].length : bullet![1].length + 1 + bullet![3].length
      contentIndent = pad
      items.push([ordered ? number![5] : bullet![4]])
      i++
      continue
    }
    if (!line.trim()) {
      // A blank line continues the item only when indented content follows.
      const next = lines[i + 1]
      if (next !== undefined && next.trim() && leading(next) >= contentIndent) {
        items[items.length - 1].push("")
        i++
        continue
      }
      break
    }
    if (leading(line) >= Math.max(contentIndent, indent + 1)) {
      items[items.length - 1].push(line.slice(Math.min(contentIndent, leading(line))))
      i++
      continue
    }
    if (marker === null && (bullet || number) && leading(line) > indent) {
      items[items.length - 1].push(line.slice(Math.min(contentIndent, leading(line))))
      i++
      continue
    }
    // A lazy continuation of the item's paragraph.
    if (!bullet && !number && !FENCE.test(line) && !HEADING.test(line) && !QUOTE.test(line)) {
      items[items.length - 1].push(line.trim())
      i++
      continue
    }
    break
  }
  return [
    {
      kind: "list",
      ordered,
      start: ordered ? Number(firstOrdered![2]) : 1,
      items: items.map((body) => parseLines(body)),
    },
    i,
  ]
}

function leading(line: string) {
  return line.length - line.trimStart().length
}

// Inline Markdown to styled segments over `base`.
function inline(text: string, base: Style): Row {
  const out: Row = []
  const push = (value: string, style: Style) => {
    if (!value) {
      return
    }
    const last = out[out.length - 1]
    if (last !== undefined && sameStyle(last.style, style)) {
      last.text += value
    } else {
      out.push({ text: value, style })
    }
  }
  const walk = (source: string, style: Style) => {
    let i = 0
    let buffer = ""
    const flush = () => {
      push(buffer, style)
      buffer = ""
    }
    while (i < source.length) {
      const rest = source.slice(i)
      const ch = source[i]
      if (ch === "\\" && i + 1 < source.length && /[!-/:-@[-`{-~]/.test(source[i + 1])) {
        buffer += source[i + 1]
        i += 2
        continue
      }
      if (ch === "\n") {
        // A soft break reads as a space.
        buffer += " "
        i++
        continue
      }
      if (ch === "`") {
        const ticks = /^`+/.exec(rest)![0]
        const end = source.indexOf(ticks, i + ticks.length)
        if (end > 0) {
          flush()
          let code = source.slice(i + ticks.length, end).replace(/\n/g, " ")
          if (code.startsWith(" ") && code.endsWith(" ") && code.trim()) {
            code = code.slice(1, -1)
          }
          push(code, merge(style, STYLES.code))
          i = end + ticks.length
          continue
        }
      }
      const strong = /^(\*\*|__)(?=\S)([\s\S]*?\S)\1/.exec(rest)
      if (strong) {
        flush()
        walk(strong[2], merge(style, { bold: true }))
        i += strong[0].length
        continue
      }
      const strike = /^~~(?=\S)([\s\S]*?\S)~~/.exec(rest)
      if (strike) {
        flush()
        walk(strike[1], merge(style, { strike: true }))
        i += strike[0].length
        continue
      }
      const em = /^([*_])(?=\S)([\s\S]*?\S)\1(?![*_\w])/.exec(rest)
      if (em && !(ch === "_" && /\w/.test(source[i - 1] ?? ""))) {
        flush()
        walk(em[2], merge(style, { italic: true }))
        i += em[0].length
        continue
      }
      const link = /^\[([^\]]+)\]\(([^)\s]+)(?:\s+"[^"]*")?\)/.exec(rest)
      if (link) {
        flush()
        walk(link[1], merge(style, { ...STYLES.link, link: link[2] }))
        i += link[0].length
        continue
      }
      const auto = /^<(https?:\/\/[^>\s]+)>/.exec(rest)
      if (auto) {
        flush()
        push(auto[1], merge(style, { ...STYLES.link, link: auto[1] }))
        i += auto[0].length
        continue
      }
      buffer += ch
      i++
    }
    flush()
  }
  walk(text, base)
  return out
}

function sameStyle(a: Style, b: Style) {
  return (
    a.fg === b.fg &&
    a.bg === b.bg &&
    !!a.bold === !!b.bold &&
    !!a.italic === !!b.italic &&
    !!a.underline === !!b.underline &&
    !!a.strike === !!b.strike &&
    !!a.dim === !!b.dim &&
    a.link === b.link
  )
}

// Render blocks to rows of `width`; top-level blocks are a blank row apart.
function renderBlocks(blocks: Block[], width: number, base: Style, separated = true): Row[] {
  const rows: Row[] = []
  let newLine = false
  for (const block of blocks) {
    if (separated && newLine) {
      rows.push([])
    }
    rows.push(...renderBlock(block, width, base))
    newLine = block.kind !== "hr"
  }
  return rows
}

function renderBlock(block: Block, width: number, base: Style): Row[] {
  switch (block.kind) {
    case "paragraph":
      return wrapText(inline(block.text, merge(base, STYLES.paragraph)), width)
    case "heading": {
      const style = merge(base, lookup(STYLES, `h${block.level}`, STYLES.h6))
      const rows = wrapText(inline(block.text, style), width)
      return block.level === 1 ? rows.map((row) => centerRow(row, width)) : rows
    }
    case "code":
      return renderCode(block.text, block.lang, width)
    case "quote": {
      const inner = renderBlocks(block.blocks, Math.max(1, width - 4), merge(base, STYLES.quote), false)
      return inner.map((row) => [{ text: "▌ ", style: merge(base, STYLES.quote) }, ...row])
    }
    case "list":
      return renderList(block, width, base)
    case "hr":
      return [[{ text: "-".repeat(width), style: {} }], []]
    case "table":
      return renderTable(block, width, base)
  }
}

function renderCode(code: string, lang: string, width: number): Row[] {
  const inner = Math.max(1, width - 2)
  const fill = STYLES.codeFill
  const rows: Row[] = [[{ text: " ".repeat(width), style: fill }]]
  for (const line of highlight(code.replace(/\s+$/, ""), lang)) {
    const withBg = line.map((part) => ({ text: part.text, style: merge(part.style, { bg: colors.background }) }))
    for (const wrapped of wrapText(withBg, inner)) {
      rows.push([{ text: " ", style: fill }, ...padRow(wrapped, inner, fill), { text: " ", style: fill }])
    }
  }
  rows.push([{ text: " ".repeat(width), style: fill }])
  return rows
}

function renderList(block: Extract<Block, { kind: "list" }>, width: number, base: Style): Row[] {
  const rows: Row[] = []
  const last = block.start + block.items.length
  const numberWidth = String(last).length + 2
  block.items.forEach((item, index) => {
    const gutter = block.ordered ? numberWidth : 3
    const inner = renderBlocks(item, Math.max(1, width - gutter), base, false)
    inner.forEach((row, line) => {
      let lead: string
      if (block.ordered) {
        lead = line === 0 ? `${String(block.start + index).padStart(numberWidth - 1)} ` : " ".repeat(numberWidth)
      } else {
        lead = line === 0 ? " • " : "   "
      }
      rows.push([{ text: lead, style: block.ordered ? STYLES.number : STYLES.bullet }, ...row])
    })
  })
  return rows
}

function renderTable(block: Extract<Block, { kind: "table" }>, width: number, base: Style): Row[] {
  const columns = Math.max(block.header.length, ...block.rows.map((row) => row.length))
  const header = Array.from({ length: columns }, (_, index) => inline(block.header[index] ?? "", merge(base, STYLES.tableHeader)))
  const body = block.rows.map((row) =>
    Array.from({ length: columns }, (_, index) => inline(row[index] ?? "", merge(base, STYLES.paragraph))),
  )
  const widths = Array.from({ length: columns }, (_, index) =>
    Math.max(...[header[index], ...body.map((row) => row[index])].map((cell) => cell.reduce((sum, part) => sum + [...part.text].length, 0))),
  )
  // Too wide for the page: take columns from the widest until it fits; cells then wrap.
  const room = Math.max(columns * 3, width - (columns - 1) * 2 - 2)
  while (widths.reduce((sum, value) => sum + value, 0) > room) {
    const widest = widths.indexOf(Math.max(...widths))
    if (widths[widest] <= 3) {
      break
    }
    widths[widest]--
  }
  const border = STYLES.tableBorder
  const line = (cells: Row[]) => {
    const wrapped = cells.map((cell, index) => wrapText(cell, Math.max(1, widths[index])))
    const height = Math.max(1, ...wrapped.map((lines) => lines.length))
    return Array.from({ length: height }, (_, at) => {
      const row: Row = [{ text: " ", style: border }]
      wrapped.forEach((lines, index) => {
        if (index > 0) {
          row.push({ text: "  ", style: border })
        }
        row.push(...padRow(lines[at] ?? [], widths[index]))
      })
      row.push({ text: " ", style: border })
      return row
    })
  }
  const total = widths.reduce((sum, value) => sum + value, 0) + (columns - 1) * 2 + 2
  // Rich starts a Markdown table with an empty row, then the blank top edge.
  const rows: Row[] = [[], [{ text: " ".repeat(total), style: border }], ...line(header)]
  rows.push([{ text: " ", style: border }, { text: "─".repeat(total - 2), style: border }, { text: " ", style: border }])
  for (const row of body) {
    rows.push(...line(row))
  }
  rows.push([{ text: " ".repeat(total), style: border }])
  return rows
}

// Markdown source to rows of `width`.
function renderMarkdown(source: string, width: number): Row[] {
  return renderBlocks(parse(source), width, {})
}

export { inline, parse, renderMarkdown }
export type { Block }
