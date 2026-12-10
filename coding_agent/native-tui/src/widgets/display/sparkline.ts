// A series as ▁▂▃▅▇ bars, stretched to the card and colored by height.
import { text } from "../../expr.ts"
import { colors } from "../../palette.ts"
import type { Row } from "../../text.ts"
import { compact, gradient, str, toneColor, toneOf, toneStops, type DisplayKind } from "../kit.ts"

const TICKS = "▁▂▃▄▅▆▇█"

export const sparkline: DisplayKind = {
  layout: "card",
  parse(raw) {
    const values = Array.isArray(raw.values) ? raw.values.filter((v): v is number => typeof v === "number" && Number.isFinite(v)) : []
    return str(raw.label) && values.length >= 2 ? { label: raw.label, values: values.slice(-120), tone: str(raw.tone) } : null
  },
  render(data, { scope, width }) {
    const tone = toneOf(data, scope)
    const values = (data.values as number[]).slice(-width)
    const low = Math.min(...values)
    const high = Math.max(...values)
    const stops = toneStops(tone)
    const span = Math.max(values.length, Math.min(width, values.length * 3))
    const line: Row = []
    for (let i = 0; i < span; i++) {
      const at = span > 1 ? (i * (values.length - 1)) / (span - 1) : 0
      const j = Math.floor(at)
      const v = values[j] + ((values[j + 1] ?? values[j]) - values[j]) * (at - j)
      const level = high > low ? (v - low) / (high - low) : 0.5
      line.push({ text: TICKS[Math.round(level * 7)], style: { fg: gradient(stops, level) } })
    }
    const stats: Row = [
      { text: "↓", style: { fg: colors.muted } }, { text: `${compact(low)} `, style: { fg: colors.subtext } },
      { text: "↑", style: { fg: colors.muted } }, { text: `${compact(high)} `, style: { fg: colors.subtext } },
      { text: "● ", style: { fg: toneColor(tone) } }, { text: compact(values[values.length - 1]), style: { fg: colors.foreground, bold: true } },
    ]
    return { rows: [line, stats], title: text(data.label, scope), color: toneColor(tone) }
  },
}
