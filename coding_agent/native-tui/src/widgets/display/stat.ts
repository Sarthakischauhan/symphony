// A headline number: the value large in its tone's gradient, and an optional ▲/▼ change line.
import { text } from "../../expr.ts"
import { colors } from "../../palette.ts"
import type { Row } from "../../text.ts"
import { gradientText, str, tagged, toneColor, toneOf, toneStops, vivid, type DisplayKind } from "../kit.ts"

export const stat: DisplayKind = {
  layout: "card",
  parse: (raw) => (str(raw.label) && tagged(raw.value) !== null ? { label: raw.label, value: raw.value, delta: str(raw.delta), tone: str(raw.tone) } : null),
  render(data, { scope }) {
    const tone = toneOf(data, scope)
    const rows: Row[] = [gradientText(text(data.value, scope), toneStops(tone), { bold: true })]
    if (str(data.delta)) {
      const delta = text(data.delta, scope)
      const down = /^\s*[-−▼↓]/.test(delta)
      const up = /^\s*[+▲↑]/.test(delta)
      rows.push([
        { text: down ? "▼ " : up ? "▲ " : "• ", style: { fg: down ? vivid(colors.keyword) : up ? vivid(colors.string) : colors.muted } },
        { text: delta.replace(/^\s*[+\-−▲▼↑↓]\s*/, ""), style: { fg: colors.subtext } },
      ])
    }
    return { rows, title: text(data.label, scope), color: toneColor(tone) }
  },
}
