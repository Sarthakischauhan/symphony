// Text typed straight into the widget: text, textarea (Enter adds a line) and number.
import { colors } from "../../palette.ts"
import type { Row } from "../../text.ts"
import { toneColor, type ControlKind } from "../kit.ts"

export const input: ControlKind = {
  typed: true,
  needsOptions: false,
  hint: "type to edit",
  initial: (f) => (typeof f.default === "string" || typeof f.default === "number" ? String(f.default) : ""),
  render(f, value, { focused }) {
    const shown = String(value).split(/\r?\n/).join(" ⏎ ")
    const row: Row = [{ text: "▏", style: { fg: focused ? toneColor(f.tone) : colors.edge } }]
    if (shown) row.push({ text: shown, style: { fg: colors.foreground } })
    if (focused) row.push({ text: "█", style: { fg: toneColor(f.tone) } })
    if (!shown) row.push({ text: f.placeholder || "empty", style: { fg: "#5a5a62", italic: true } })
    if (shown && f.unit) row.push({ text: ` ${f.unit}`, style: { fg: colors.muted } })
    return row
  },
  move: (_f, value, _step, cursor) => ({ value, cursor }),
  toggle: (_f, value) => value,
  scope(f, value) {
    if (f.type !== "number") return String(value)
    const n = Number(value)
    return String(value).trim() !== "" && Number.isFinite(n) ? n : 0
  },
  submit(f, value) {
    const textValue = String(value)
    if (!textValue.trim()) return f.required ? { error: `${f.label} is required` } : { skip: true }
    if (f.type !== "number") return { value: textValue }
    const n = Number(textValue)
    return Number.isFinite(n) ? { value: n } : { error: `${f.label} must be a number` }
  },
}
