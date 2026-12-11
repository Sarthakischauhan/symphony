// Symphony's display parts: Stat, Badge, Steps, Divider and Callout, in the look of the agent
// widgets they replace. They take no keys; their props may be live ($state, $template).

import type { ComponentRenderContext } from "@json-render/tui"
import { widthOf, wrap } from "tui"

import { colors } from "../../palette.ts"
import type { Row } from "../../text.ts"
import { drawRow, gradientText, INK, labelled, mix, str, toneColor, toneStops, vivid } from "../paint.ts"

function Stat(ctx: ComponentRenderContext) {
  const props = ctx.node.props
  const rect = labelled(ctx.frame, ctx.rect, props.label)
  drawRow(ctx.frame, rect, gradientText(str(props.value), toneStops(props.tone), { bold: true }))
  const delta = str(props.delta)
  if (delta) {
    const down = /^\s*[-−▼↓]/.test(delta)
    const up = /^\s*[+▲↑]/.test(delta)
    drawRow(ctx.frame, rect, [
      { text: down ? "▼ " : up ? "▲ " : "• ", style: { fg: down ? vivid(colors.keyword) : up ? vivid(colors.string) : colors.muted } },
      { text: delta.replace(/^\s*[+\-−▲▼↑↓]\s*/, ""), style: { fg: colors.subtext } },
      { text: str(props.caption) ? `  ${str(props.caption)}` : "", style: { fg: colors.muted } },
    ], 1)
  } else if (str(props.caption)) {
    drawRow(ctx.frame, rect, [{ text: str(props.caption), style: { fg: colors.muted } }], 1)
  }
}

function Badge(ctx: ComponentRenderContext) {
  drawRow(ctx.frame, ctx.rect, [{ text: ` ${str(ctx.node.props.label)} `, style: { fg: INK, bg: toneColor(ctx.node.props.tone), bold: true } }])
}

const LOOK: Record<string, { icon: string; fg: string }> = {
  done: { icon: "✔", fg: vivid(colors.string) },
  active: { icon: "◉", fg: "#ff6ac1" },
  todo: { icon: "○", fg: colors.muted },
  failed: { icon: "✖", fg: vivid(colors.keyword) },
}

function Steps(ctx: ComponentRenderContext) {
  const raw = Array.isArray(ctx.node.props.items) ? Array.from(ctx.node.props.items) : []
  const items = raw.filter((item) => item !== null && typeof item === "object")
    .map((item) => {
      const status = str((item as Record<string, unknown>).status)
      return { label: str((item as Record<string, unknown>).label), status: status in LOOK ? status : status === "pending" ? "todo" : status === "error" ? "failed" : "todo" }
    })
  const row: Row = []
  items.forEach((item, index) => {
    const look = LOOK[item.status]
    if (index) row.push({ text: " ── ", style: { fg: items[index - 1].status === "done" ? mix(vivid(colors.string), colors.background, 0.4) : "#3a3a42" } })
    row.push({ text: `${look.icon} `, style: { fg: look.fg, bold: true } })
    row.push({ text: item.label, style: { fg: item.status === "todo" ? colors.muted : colors.foreground, bold: item.status === "active" } })
  })
  drawRow(ctx.frame, ctx.rect, row)
}

function Divider(ctx: ComponentRenderContext) {
  const label = str(ctx.node.props.label)
  const lead: Row = label ? [{ text: "── ", style: { fg: colors.edge } }, ...gradientText(label, toneStops(""), { bold: true }), { text: " ", style: {} }] : []
  const used = lead.reduce((sum, part) => sum + widthOf(part.text), 0)
  drawRow(ctx.frame, ctx.rect, [...lead, { text: "─".repeat(Math.max(0, ctx.rect.columns - used)), style: { fg: "#2f2f37" } }])
}

const MARKS: Record<string, string> = { info: "●", success: "✔", warn: "▲", danger: "✖" }

function Callout(ctx: ComponentRenderContext) {
  const tone = str(ctx.node.props.tone, "info")
  const color = toneColor(tone, colors.subtext)
  const name = tone === "destructive" ? "danger" : tone === "warning" ? "warn" : tone
  const lines = wrap(str(ctx.node.props.content), Math.max(1, ctx.rect.columns - 2))
  lines.forEach((line, index) => {
    drawRow(ctx.frame, ctx.rect, [
      { text: index ? "  " : `${MARKS[name] ?? "│"} `, style: { fg: color, bold: true } },
      { text: line, style: { fg: index ? colors.subtext : colors.foreground } },
    ], index)
  })
}

export { Badge, Callout, Divider, Stat, Steps }
