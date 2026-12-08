// Styled text as plain data: a row is a list of segments, each one style.
// Wrapping follows Rich's Text.wrap: break at spaces, drop the space at the
// break, and split a word wider than the line.

import { truncate, widthOf } from "tui"

type Style = {
  fg?: string
  bg?: string
  bold?: boolean
  italic?: boolean
  underline?: boolean
  strike?: boolean
  dim?: boolean
  link?: string
}

type Seg = { text: string; style: Style }
type Row = Seg[]

function seg(text: string, style: Style = {}) {
  return { text, style }
}

function rowWidth(row: Row) {
  let width = 0
  for (const part of row) {
    width += widthOf(part.text)
  }
  return width
}

function plain(row: Row) {
  return row.map((part) => part.text).join("")
}

function merge(under: Style, over: Style) {
  return {
    fg: over.fg ?? under.fg,
    bg: over.bg ?? under.bg,
    bold: over.bold ?? under.bold,
    italic: over.italic ?? under.italic,
    underline: over.underline ?? under.underline,
    strike: over.strike ?? under.strike,
    dim: over.dim ?? under.dim,
    link: over.link ?? under.link,
  }
}

// Characters of a row, each with its style, so wrapping can cut anywhere.
function cells(row: Row) {
  const out: { ch: string; style: Style }[] = []
  for (const part of row) {
    for (const ch of part.text) {
      out.push({ ch, style: part.style })
    }
  }
  return out
}

function join(chars: { ch: string; style: Style }[]) {
  const row: Row = []
  for (const item of chars) {
    const last = row[row.length - 1]
    if (last !== undefined && last.style === item.style) {
      last.text += item.ch
    } else {
      row.push({ text: item.ch, style: item.style })
    }
  }
  return row
}

// Wrap one logical line to `width` columns.
function wrapRow(row: Row, width: number) {
  if (width <= 0) {
    return [row]
  }
  const chars = cells(row)
  const lines: Row[] = []
  let start = 0
  while (start < chars.length) {
    let used = 0
    let end = start
    let lastSpace = -1
    while (end < chars.length) {
      const w = widthOf(chars[end].ch)
      if (used + w > width) {
        break
      }
      if (chars[end].ch === " ") {
        lastSpace = end
      }
      used += w
      end++
    }
    if (end >= chars.length) {
      lines.push(join(chars.slice(start)))
      break
    }
    let cut = end
    let next = end
    if (chars[end].ch === " ") {
      next = end
      while (next < chars.length && chars[next].ch === " ") {
        next++
      }
    } else if (lastSpace > start) {
      cut = lastSpace
      next = lastSpace
      while (next < chars.length && chars[next].ch === " ") {
        next++
      }
    }
    // Rich drops the spaces at a break.
    let trim = cut
    while (trim > start && chars[trim - 1].ch === " ") {
      trim--
    }
    lines.push(join(chars.slice(start, trim)))
    start = next === start ? start + 1 : next
  }
  if (lines.length === 0) {
    lines.push([])
  }
  return lines
}

// Split on newlines, then wrap each line.
function wrapText(row: Row, width: number) {
  const out: Row[] = []
  let current: Row = []
  for (const part of row) {
    const pieces = part.text.split("\n")
    pieces.forEach((piece, index) => {
      if (index > 0) {
        out.push(...wrapRow(current, width))
        current = []
      }
      if (piece) {
        current.push({ text: piece, style: part.style })
      }
    })
  }
  out.push(...wrapRow(current, width))
  return out
}

// Crop a row to `width` columns, with an ellipsis when it is cut.
function cropRow(row: Row, width: number, ellipsis = true) {
  if (rowWidth(row) <= width) {
    return row
  }
  const out: Row = []
  let room = width
  for (const part of row) {
    if (room <= 0) {
      break
    }
    const w = widthOf(part.text)
    if (w <= room) {
      out.push(part)
      room -= w
      continue
    }
    out.push({ text: truncate(part.text, room, ellipsis ? "…" : ""), style: part.style })
    room = 0
  }
  return out
}

// Pad a row with spaces in `style` to `width` columns.
function padRow(row: Row, width: number, style: Style = {}) {
  const gap = width - rowWidth(row)
  return gap > 0 ? [...row, { text: " ".repeat(gap), style }] : row
}

// Center a row in `width`, as Rich justifies "center".
function centerRow(row: Row, width: number) {
  const gap = width - rowWidth(row)
  if (gap <= 0) {
    return row
  }
  return [{ text: " ".repeat(Math.floor(gap / 2)), style: {} }, ...row]
}

// A record's value for `key`, or `fallback`. A compiled record has no undefined for a missing key.
function lookup<T>(record: Record<string, T>, key: string, fallback: T) {
  return Object.keys(record).includes(key) ? record[key] : fallback
}

export { centerRow, lookup, cropRow, join, merge, padRow, plain, rowWidth, seg, wrapRow, wrapText }
export type { Row, Seg, Style }
