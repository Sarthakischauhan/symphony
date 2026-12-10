// A bounded value as a gradient bar, with the value and its share of the range.
import { resolve, text } from "../../expr.ts"
import { colors } from "../../palette.ts"
import { widthOf } from "tui"
import { bar, finite, str, tagged, toneColor, toneOf, toneStops, withUnit, type DisplayKind } from "../kit.ts"

export const meter: DisplayKind = {
  layout: "card",
  parse(raw) {
    const min = finite(raw.min, 0)
    const max = finite(raw.max, 100)
    return str(raw.label) && tagged(raw.value) !== null && max > min ? { label: raw.label, value: raw.value, min, max, unit: str(raw.unit), tone: str(raw.tone) } : null
  },
  render(data, { scope, width }) {
    const tone = toneOf(data, scope)
    const min = data.min as number
    const max = data.max as number
    const unit = str(data.unit)
    const raw = resolve(data.value, scope)
    const value = typeof raw === "number" ? raw : Number(raw)
    const ok = raw !== null && Number.isFinite(value)
    const ratio = ok ? (value - min) / (max - min) : 0
    const label = ok ? withUnit(value, unit) : "—"
    const percent = ok && unit !== "%" ? `${Math.round(Math.max(0, Math.min(1, ratio)) * 100)}%` : ""
    const gap = Math.max(1, width - widthOf(label) - widthOf(percent))
    return {
      title: text(data.label, scope),
      color: toneColor(tone),
      rows: [
        [{ text: label, style: { fg: colors.foreground, bold: true } }, { text: " ".repeat(gap), style: {} }, { text: percent, style: { fg: toneColor(tone) } }],
        bar(width, ratio, toneStops(tone), "█", "░", "#2b2b33"),
      ],
    }
  },
}
