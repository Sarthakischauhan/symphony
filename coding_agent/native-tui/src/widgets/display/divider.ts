// A rule across the widget, with an optional gradient label.
import { text } from "../../expr.ts"
import { colors } from "../../palette.ts"
import { rowWidth, type Row } from "../../text.ts"
import { gradientText, str, toneStops, type DisplayKind } from "../kit.ts"

export const divider: DisplayKind = {
  layout: "line",
  parse: (raw) => ({ label: str(raw.label) }),
  render(data, { scope, width }) {
    const label = text(data.label, scope)
    const lead: Row = label ? [{ text: "── ", style: { fg: colors.edge } }, ...gradientText(label, toneStops(""), { bold: true }), { text: " ", style: {} }] : []
    return { rows: [[...lead, { text: "─".repeat(Math.max(0, width - rowWidth(lead))), style: { fg: "#2f2f37" } }]], title: "", color: colors.edge }
  },
}
