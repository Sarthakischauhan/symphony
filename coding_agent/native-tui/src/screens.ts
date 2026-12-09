// The Textual interface's modal screens. The server lays each one out as a page for this
// terminal's size (`web/screens.py`): fills, borders and styled rows, one scrolling region, and
// the keys and clicks it answers. This draws pages and scrolls them; every other key a page
// lists goes back to the server, which answers with the next page.

import { type Color, type Frame, paint, text } from "tui"

import type { RichRow } from "./api.ts"
import { colors } from "./palette.ts"
import { cropRow, rowWidth } from "./text.ts"
import type { Row } from "./text.ts"

type Op =
  | { op: "fill"; x: number; y: number; columns: number; rows: number; bg: string }
  | { op: "border"; x: number; y: number; columns: number; rows: number; fg: string; bg: string; kind: string; title: RichRow }
  | { op: "text"; x: number; y: number; row: RichRow; width: number | null }

type PageScroll = {
  x: number
  y: number
  columns: number
  rows: number
  lines: RichRow[]
  bg: string
  bar: { back: string; thumb: string }
  offset: number
  reset: boolean
}

type Page = {
  backdrop: { dim?: number; fill?: string }
  ops: Op[]
  scroll: PageScroll | null
  keys: Record<string, string>
  hits: { x: number; y: number; columns: number; rows: number; action: string }[]
  refresh: number
  input: {
    x: number
    y: number
    columns: number
    placeholder: string
    password: boolean
    fg: string
    placeholder_fg: string
    bg: string
  } | null
}

type OpenScreen = {
  name: string
  argument: string
  state: Record<string, unknown>
  page: Page | null
  offset: number
  // What is typed in the page's text field.
  value: string
}

const BORDERS: Record<string, string[]> = {
  // top-left, top, top-right, side, bottom-left, bottom, bottom-right
  round: ["╭", "─", "╮", "│", "╰", "─", "╯"],
  solid: ["┌", "─", "┐", "│", "└", "─", "┘"],
  heavy: ["┏", "━", "┓", "┃", "┗", "━", "┛"],
}

function segments(row: RichRow): Row {
  return row.map((part) => ({ text: part.t, style: part.s }))
}

function drawRich(frame: Frame, x: number, y: number, row: RichRow, width: number | null = null) {
  let column = x
  for (const part of width === null ? segments(row) : cropRow(segments(row), width, false)) {
    const style = part.style
    text(frame, column, y, part.text, {
      fg: (style.fg ?? colors.foreground) as Color,
      bg: style.bg as Color | undefined,
      bold: style.bold,
      italic: style.italic,
      underline: style.underline,
      strikethrough: style.strike,
      dim: style.dim,
    })
    column += rowWidth([part])
  }
}

// How tui keeps a truecolor color in a style (cells/style.js), and the flag of its packed styles.
const RGB = 16777216
const PACKED = 0x80000000

// Textual's translucent screen backgrounds (`background: rgba(0, 0, 0, a)`): every color under
// the screen, text and background, is blended toward black, dropping the fraction as Textual does.
function dim(frame: Frame, alpha: number) {
  const cells = frame.cells
  const styles = frame.styles
  const keep = 1 - alpha
  const blend = (value: number) => {
    const rgb = value & 0xffffff
    const r = Math.floor(((rgb >> 16) & 0xff) * keep)
    const g = Math.floor(((rgb >> 8) & 0xff) * keep)
    const b = Math.floor((rgb & 0xff) * keep)
    return `#${((r << 16) | (g << 8) | b).toString(16).padStart(6, "0")}` as Color
  }
  const colorOf = (value: number, fallback: string): Color => {
    if (value === -1) {
      return blend(Number.parseInt(fallback.slice(1), 16))
    }
    if (value & RGB) {
      return blend(value)
    }
    return value as Color
  }
  const cache = new Map<number, number>()
  for (let index = 0; index < cells.styles.length; index++) {
    const id = cells.styles[index]
    let next = cache.get(id)
    if (next === undefined) {
      if (id & PACKED) {
        next = id
      } else {
        const attrs = styles.attributes[id] ?? 0
        next = styles.style({
          fg: colorOf(styles.foregrounds[id] ?? -1, colors.foreground),
          bg: colorOf(styles.backgrounds[id] ?? -1, colors.background),
          bold: (attrs & 1) !== 0,
          dim: (attrs & 2) !== 0,
          italic: (attrs & 4) !== 0,
          underline: (attrs & 8) !== 0,
          inverse: (attrs & 16) !== 0,
          strikethrough: (attrs & 32) !== 0,
          link: styles.links[id] || undefined,
        })
      }
      cache.set(id, next)
    }
    cells.styles[index] = next
  }
}

// Textual's vertical scrollbar (ScrollBarRender.render_bar), in eighths of a cell.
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

function maxOffset(scroll: PageScroll) {
  return Math.max(0, scroll.lines.length - scroll.rows)
}

// Draw an open screen over what is on screen now.
function drawScreen(frame: Frame, open: OpenScreen) {
  const page = open.page
  if (page === null) {
    return
  }
  if (page.backdrop.dim !== undefined) {
    dim(frame, page.backdrop.dim)
  } else if (page.backdrop.fill !== undefined) {
    paint(frame, frame.rect, { bg: page.backdrop.fill as Color })
  }
  for (const op of page.ops) {
    if (op.op === "fill") {
      paint(frame, { x: op.x, y: op.y, columns: op.columns, rows: op.rows }, { bg: op.bg as Color })
    } else if (op.op === "border") {
      const chars = BORDERS[op.kind] ?? BORDERS.round
      const style = { fg: op.fg as Color, bg: op.bg as Color }
      const right = op.x + op.columns - 1
      const bottom = op.y + op.rows - 1
      text(frame, op.x, op.y, chars[0] + chars[1].repeat(Math.max(0, op.columns - 2)) + chars[2], style)
      text(frame, op.x, bottom, chars[4] + chars[5].repeat(Math.max(0, op.columns - 2)) + chars[6], style)
      for (let row = op.y + 1; row < bottom; row++) {
        text(frame, op.x, row, chars[3], style)
        text(frame, right, row, chars[3], style)
      }
      if (op.title.length) {
        drawRich(frame, op.x + 1, op.y, op.title, op.columns - 2)
      }
    } else {
      drawRich(frame, op.x, op.y, op.row, op.width)
    }
  }
  const field = page.input
  if (field !== null) {
    const shown = open.value ? (field.password ? "•".repeat(open.value.length) : open.value) : field.placeholder
    const visible = shown.length >= field.columns ? shown.slice(shown.length - field.columns + 1) : shown
    paint(frame, { x: field.x, y: field.y, columns: field.columns, rows: 1 }, { bg: field.bg as Color })
    text(frame, field.x, field.y, visible, { fg: (open.value ? field.fg : field.placeholder_fg) as Color, bg: field.bg as Color })
    // Textual's input cursor: a reversed cell after the text (on the placeholder's first letter when empty).
    const at = open.value ? visible.length : 0
    const under = open.value ? " " : visible.slice(0, 1) || " "
    text(frame, field.x + at, field.y, under, { fg: field.bg as Color, bg: field.fg as Color })
  }
  const scroll = page.scroll
  if (scroll !== null) {
    open.offset = Math.max(0, Math.min(open.offset, maxOffset(scroll)))
    const bar = scroll.lines.length > scroll.rows
    const width = bar ? scroll.columns - 1 : scroll.columns
    paint(frame, { x: scroll.x, y: scroll.y, columns: width, rows: scroll.rows }, { bg: scroll.bg as Color })
    for (let row = 0; row < scroll.rows; row++) {
      const line = scroll.lines[open.offset + row]
      if (line !== undefined) {
        drawRich(frame, scroll.x, scroll.y + row, line, width)
      }
    }
    if (bar) {
      scrollbar(frame, scroll.x + width, scroll.y, scroll.rows, scroll.lines.length, open.offset, scroll.bar.back, scroll.bar.thumb)
    }
  }
}

// Scroll keys the open screen handles itself. Returns whether the key moved it.
function scrollKey(open: OpenScreen, name: string) {
  const scroll = open.page?.scroll ?? null
  if (scroll === null) {
    return false
  }
  const steps: Record<string, number> = {
    up: -1,
    down: 1,
    pageup: -Math.max(1, scroll.rows - 1),
    pagedown: Math.max(1, scroll.rows - 1),
    home: -scroll.lines.length,
    end: scroll.lines.length,
  }
  const step = steps[name]
  if (step === undefined) {
    return false
  }
  open.offset = Math.max(0, Math.min(maxOffset(scroll), open.offset + step))
  return true
}

function screenHit(open: OpenScreen, x: number, y: number) {
  const hit = (open.page?.hits ?? []).find((item) => y >= item.y && y < item.y + item.rows && x >= item.x && x < item.x + item.columns)
  return hit?.action ?? null
}

export { drawScreen, screenHit, scrollKey }
export type { OpenScreen, Page }
