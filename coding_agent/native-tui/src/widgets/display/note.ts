// A paragraph of text, wrapped to the widget.
import { text } from "../../expr.ts"
import { colors } from "../../palette.ts"
import { wrapText } from "../../text.ts"
import { str, toneColor, toneOf, type DisplayKind } from "../kit.ts"

export const note: DisplayKind = {
  layout: "line",
  parse: (raw) => (str(raw.content) ? { content: raw.content, tone: str(raw.tone) } : null),
  render(data, { scope, width }) {
    const tone = toneOf(data, scope)
    const fg = tone ? toneColor(tone, colors.foreground) : colors.subtext
    return { rows: wrapText([{ text: text(data.content, scope), style: { fg } }], width), title: "", color: fg }
  },
}
