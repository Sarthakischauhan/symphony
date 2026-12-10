// A bounded number on a gradient track, its value in a pill beside it.
import { widthOf } from "tui"
import { colors } from "../../palette.ts"
import type { Row } from "../../text.ts"
import { compact, gradient, INK, toneStops, TRACK, withUnit, type ControlKind } from "../kit.ts"

export const slider: ControlKind = {
  typed: false,
  needsOptions: false,
  hint: "←→ slide",
  initial: (f) => String(typeof f.default === "number" ? Math.max(f.min, Math.min(f.max, f.default)) : f.min),
  render(f, value, { focused, width }) {
    const n = Number(value)
    const stops = toneStops(f.tone)
    const shown = withUnit(n, f.unit)
    const range = `${compact(f.min)}–${compact(f.max)}`
    const track = Math.max(6, Math.min(36, width - widthOf(shown) - widthOf(range) - 6))
    const ratio = f.max > f.min ? (n - f.min) / (f.max - f.min) : 0
    const at = Math.round(Math.max(0, Math.min(1, ratio)) * (track - 1))
    const row: Row = []
    for (let i = 0; i < track; i++) {
      if (i === at) row.push({ text: "●", style: { fg: focused ? "#ffffff" : gradient(stops, ratio), bold: true } })
      else if (i < at) row.push({ text: "━", style: { fg: gradient(stops, track > 1 ? i / (track - 1) : 1) } })
      else row.push({ text: "─", style: { fg: TRACK } })
    }
    row.push({ text: "  ", style: {} }, { text: ` ${shown} `, style: { fg: INK, bg: gradient(stops, ratio), bold: true } }, { text: `  ${range}`, style: { fg: colors.muted } })
    return row
  },
  move(f, value, step, cursor) {
    const last = Math.floor((f.max - f.min) / f.step + 1e-10)
    const index = Math.max(0, Math.min(last, Math.round((Number(value) - f.min) / f.step) + step))
    return { value: String(Number((f.min + index * f.step).toPrecision(15))), cursor }
  },
  toggle: (_f, value) => value,
  scope: (_f, value) => Number(value),
  submit(f, value) {
    const n = Number(value)
    return Number.isFinite(n) ? { value: n } : { error: `${f.label} must be a number` }
  },
}
