// Progress through named stages: ✔ done ── ◉ active ── ○ pending, ✖ for a failed one.
import { text } from "../../expr.ts"
import { colors } from "../../palette.ts"
import { wrapText, type Row } from "../../text.ts"
import { mix, str, vivid, type DisplayKind } from "../kit.ts"

const STATUSES = ["done", "active", "pending", "error"]
type Step = { label: string; status: string }

export const steps: DisplayKind = {
  layout: "line",
  parse(raw) {
    const items = Array.isArray(raw.items)
      ? raw.items.filter((i): i is Record<string, unknown> => !!i && typeof i === "object" && typeof i.label === "string")
          .map((i): Step => ({ label: String(i.label), status: STATUSES.includes(str(i.status)) ? str(i.status) : "pending" }))
      : []
    return items.length ? { items: items.slice(0, 12) } : null
  },
  render(data, { scope, width }) {
    const look: Record<string, { icon: string; fg: string }> = {
      done: { icon: "✔", fg: vivid(colors.string) },
      active: { icon: "◉", fg: "#ff6ac1" },
      pending: { icon: "○", fg: colors.muted },
      error: { icon: "✖", fg: vivid(colors.keyword) },
    }
    const items = data.items as Step[]
    const row: Row = []
    items.forEach((item, index) => {
      const style = look[item.status]
      if (index) row.push({ text: " ── ", style: { fg: items[index - 1].status === "done" ? mix(vivid(colors.string), colors.background, 0.4) : "#3a3a42" } })
      row.push({ text: `${style.icon} `, style: { fg: style.fg, bold: true } })
      row.push({ text: text(item.label, scope), style: { fg: item.status === "pending" ? colors.muted : colors.foreground, bold: item.status === "active" } })
    })
    return { rows: wrapText(row, width), title: "", color: colors.foreground }
  },
}
