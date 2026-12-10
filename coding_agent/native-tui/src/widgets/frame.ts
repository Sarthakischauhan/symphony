// A widget drawn as a card in the transcript: title and status on the border, its blocks, one
// row per field, and the action buttons. Also says which rows and buttons the mouse can press.

import { widthOf } from "tui"

import { colors } from "../palette.ts"
import { cropRow, padRow, rowWidth, wrapText, type Row, type Style } from "../text.ts"
import { gradientText, INK, mix, SEGMENT, toneColor, toneStops, vivid, type Block, type Ctx, type Drawn } from "./kit.ts"
import { control, display } from "./registry.ts"
import { interactive, widgetScope, type Widget } from "./widget.ts"

export type Button = { x: number; columns: number; index: number }
export type Target = { focus: number; buttons: Button[] }
export type Framed = { rows: Row[]; targets: (Target | null)[] }

const INSIDE = "#0f0f14"
const FOCUS_ROW = "#1f1d2b"
const CARD_MIN = 22

function cardWidths(count: number, width: number) {
  const base = Math.floor((width - (count - 1)) / count)
  const extra = width - (count - 1) - base * count
  return Array.from({ length: count }, (_, i) => base + (i < extra ? 1 : 0))
}

function cards(drawn: Drawn[], widths: number[]): Row[] {
  const height = 2 + Math.max(...drawn.map((c) => c.rows.length))
  const rows: Row[] = Array.from({ length: height }, (): Row => [])
  drawn.forEach((c, index) => {
    const width = widths[index]
    const edge = { fg: mix(c.color, colors.background, 0.45) }
    const title = cropRow([{ text: c.title, style: { fg: c.color, bold: true } }], Math.max(1, width - 6))
    rows[0].push({ text: "╭─ ", style: edge }, ...title, { text: ` ${"─".repeat(Math.max(0, width - 5 - rowWidth(title)))}╮`, style: edge })
    for (let i = 0; i < height - 2; i++) {
      rows[i + 1].push({ text: "│ ", style: edge }, ...padRow(cropRow(c.rows[i] ?? [], width - 4), width - 4), { text: " │", style: edge })
    }
    rows[height - 1].push({ text: `╰${"─".repeat(width - 2)}╯`, style: edge })
    if (index < drawn.length - 1) rows.forEach((row) => row.push({ text: " ", style: {} }))
  })
  return rows
}

function blockRows(blocks: Block[], ctx: Ctx): Row[] {
  const rows: Row[] = []
  let i = 0
  while (i < blocks.length) {
    const kind = display(blocks[i].type)!
    if (rows.length && blocks[i].type !== "divider") rows.push([])
    if (kind.layout === "card") {
      const group: Block[] = []
      while (i < blocks.length && display(blocks[i].type)!.layout === "card") group.push(blocks[i++])
      const perRow = Math.max(1, Math.min(4, Math.floor((ctx.width + 1) / (CARD_MIN + 1))))
      for (let start = 0; start < group.length; start += perRow) {
        const slice = group.slice(start, start + perRow)
        const widths = cardWidths(slice.length, ctx.width)
        rows.push(...cards(slice.map((b, j) => display(b.type)!.render(b.data, { scope: ctx.scope, width: widths[j] - 4 })), widths))
      }
    } else if (kind.layout === "inline") {
      const line: Row = []
      while (i < blocks.length && display(blocks[i].type)!.layout === "inline") {
        const b = blocks[i++]
        if (line.length) line.push({ text: " ", style: {} })
        line.push(...display(b.type)!.render(b.data, ctx).rows.flat())
      }
      rows.push(...wrapText(line, ctx.width))
    } else {
      rows.push(...kind.render(blocks[i++].data, ctx).rows)
    }
  }
  return rows
}

function statusChip(widget: Widget): Row {
  switch (widget.status) {
    case "waiting": return [{ text: "◉ waiting for you", style: { fg: "#ff6ac1", bold: true } }]
    case "sent": return [{ text: `✓ sent ${widget.sent}`, style: { fg: vivid(colors.string) } }]
    case "submitted": return [{ text: "✓ submitted", style: { fg: vivid(colors.string) } }]
    case "cancelled": return [{ text: "✕ cancelled", style: { fg: colors.muted } }]
    case "closed": return [{ text: "closed", style: { fg: colors.muted } }]
  }
  return [{ text: "● ", style: { fg: vivid(colors.string) } }, { text: "live", style: { fg: colors.subtext } }]
}

function buttonRow(widget: Widget, focused: boolean, width: number): { row: Row; buttons: Button[] } {
  const row: Row = []
  const buttons: Button[] = []
  widget.actions.forEach((action, index) => {
    const here = focused && widget.focus === widget.fields.length + index
    const color = toneColor(action.tone || (index === 0 ? "primary" : "muted"))
    const label = ` ${index === 0 ? "⏎ " : ""}${action.label} `
    if (row.length) row.push({ text: "  ", style: {} })
    buttons.push({ x: rowWidth(row), columns: widthOf(label), index })
    if (here) row.push({ text: label, style: { fg: INK, bg: color, bold: true } })
    else if (index === 0) row.push(...gradientText(label, toneStops(action.tone), { bold: true, bg: "#1d1b2a" }))
    else row.push({ text: label, style: { fg: colors.subtext, bg: SEGMENT } })
  })
  let hint: Row
  if (widget.error) hint = [{ text: `✖ ${widget.error}`, style: { fg: vivid(colors.keyword) } }]
  else if (!interactive(widget)) hint = []
  else if (!focused) hint = [{ text: "ctrl+o to use", style: { fg: "#5f5f68" } }]
  else {
    const field = widget.fields[widget.focus]
    const adjust = field ? control(field.type)!.hint : "←→ button"
    hint = [{ text: `↑↓ row · ${adjust} · ⏎ ${widget.actions[0]?.label ?? "send"} · esc leave`, style: { fg: "#5f5f68" } }]
  }
  const gap = Math.max(3, width - rowWidth(row) - rowWidth(hint))
  return { row: cropRow([...row, { text: " ".repeat(gap), style: {} }, ...hint], width), buttons }
}

function withBg(row: Row, bg: string): Row {
  return row.map((part) => ({ text: part.text, style: { ...part.style, bg: part.style.bg ?? bg } }))
}

export function frameWidget(widget: Widget, width: number, focused: boolean): Framed {
  const inner = Math.max(10, width - 4)
  const live = interactive(widget)
  const edgeColor = focused ? vivid(colors.accent) : live ? "#3b3350" : colors.edge
  const edge: Style = { fg: edgeColor }
  const title: Row = [{ text: "✦ ", style: { fg: live ? "#ff6ac1" : colors.muted, bold: true } }, ...(live ? gradientText(widget.title, toneStops(""), { bold: true }) : [{ text: widget.title, style: { fg: colors.subtext, bold: true } }])]
  const chip = statusChip(widget)
  const titleRoom = Math.max(1, width - 9 - rowWidth(chip))
  const shownTitle = cropRow(title, titleRoom)
  const top: Row = [
    { text: "╭─ ", style: edge }, ...shownTitle,
    { text: ` ${"─".repeat(Math.max(1, width - 8 - rowWidth(shownTitle) - rowWidth(chip)))} `, style: edge },
    ...chip, { text: " ─╮", style: edge },
  ]
  if (widget.status === "closed") {
    return { rows: [[{ text: "◇ ", style: { fg: colors.muted } }, { text: widget.title, style: { fg: colors.subtext } }, { text: "  · closed", style: { fg: colors.muted } }]], targets: [null] }
  }
  const content: { row: Row; target: Target | null; bg: string }[] = []
  const info = (row: Row) => content.push({ row, target: null, bg: INSIDE })
  const scope = widgetScope(widget)
  if (widget.description) wrapText([{ text: widget.description, style: { fg: colors.subtext } }], inner).forEach(info)
  if (widget.blocks.length) {
    if (widget.description) info([])
    blockRows(widget.blocks, { scope, width: inner }).forEach(info)
  }
  if (widget.fields.length) {
    if (content.length) info([])
    const labelWidth = Math.min(24, Math.max(...widget.fields.map((f) => widthOf(f.label))) + 4)
    widget.fields.forEach((field, index) => {
      const here = focused && index === widget.focus
      const color = toneColor(field.tone)
      const label = cropRow([{ text: field.label, style: { fg: here ? colors.foreground : colors.subtext, bold: here } }], labelWidth - 4)
      const marker: Row = field.required && field.type !== "checkbox" ? [{ text: " *", style: { fg: mix(colors.keyword, INSIDE, 0.3) } }] : []
      const lead: Row = [{ text: here ? "▌ " : "  ", style: { fg: color, bold: true } }, ...padRow([...label, ...marker], labelWidth)]
      const state = { focused: here, cursor: widget.cursors[field.id] ?? 0, width: inner - rowWidth(lead) }
      content.push({ row: cropRow([...lead, ...control(field.type)!.render(field, widget.values[field.id], state)], inner), target: { focus: index, buttons: [] }, bg: here ? FOCUS_ROW : INSIDE })
    })
  }
  if (widget.actions.length || widget.error) {
    info([])
    const buttons = buttonRow(widget, focused, inner)
    content.push({ row: buttons.row, target: { focus: -1, buttons: buttons.buttons.map((b) => ({ ...b, x: b.x + 2 })) }, bg: INSIDE })
  }
  content.unshift({ row: [], target: null, bg: INSIDE })
  content.push({ row: [], target: null, bg: INSIDE })
  const rows: Row[] = [top]
  const targets: (Target | null)[] = [null]
  for (const line of content) {
    rows.push([{ text: "│", style: edge }, ...withBg([{ text: " ", style: {} }, ...padRow(line.row, inner), { text: " ", style: {} }], line.bg), { text: "│", style: edge }])
    targets.push(line.target)
  }
  rows.push([{ text: `╰${"─".repeat(width - 2)}╯`, style: edge }])
  targets.push(null)
  return { rows, targets }
}
