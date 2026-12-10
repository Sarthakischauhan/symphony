// A colored pill; neighbouring badges share a line.
import { text } from "../../expr.ts"
import { INK, str, toneColor, toneOf, type DisplayKind } from "../kit.ts"

export const badge: DisplayKind = {
  layout: "inline",
  parse: (raw) => (str(raw.text) ? { text: raw.text, tone: str(raw.tone) } : null),
  render(data, { scope }) {
    const color = toneColor(toneOf(data, scope))
    return { rows: [[{ text: ` ${text(data.text, scope)} `, style: { fg: INK, bg: color, bold: true } }]], title: "", color }
  },
}
