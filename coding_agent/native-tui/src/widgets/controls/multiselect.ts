// Any number of choices as ◉/○ chips: ←/→ moves along them, Space picks.
import { colors } from "../../palette.ts"
import type { Row } from "../../text.ts"
import { toneColor, type ControlKind } from "../kit.ts"

const picked = (value: unknown) => (Array.isArray(value) ? value : [])

export const multiselect: ControlKind = {
  typed: false,
  needsOptions: true,
  hint: "←→ move · Space pick",
  initial: (f) => (Array.isArray(f.default) ? f.default.filter((v): v is string => typeof v === "string" && f.options.some((o) => o.value === v)) : []),
  render(f, value, { focused, cursor }) {
    const color = toneColor(f.tone)
    const chosen = picked(value)
    const row: Row = []
    f.options.forEach((option, i) => {
      const on = chosen.includes(option.value)
      const here = focused && i === cursor
      if (i) row.push({ text: "  ", style: {} })
      row.push({ text: on ? "◉ " : "○ ", style: { fg: on ? color : colors.muted, bold: on } })
      row.push({ text: option.label, style: { fg: on ? colors.foreground : colors.subtext, underline: here || undefined, bold: here || undefined } })
    })
    return row
  },
  move: (f, value, step, cursor) => ({ value, cursor: (cursor + step + f.options.length) % f.options.length }),
  toggle(f, value, cursor) {
    const chosen = picked(value)
    const option = f.options[cursor]?.value
    if (!option) return chosen
    return chosen.includes(option) ? chosen.filter((v) => v !== option) : [...chosen, option]
  },
  scope: (_f, value) => picked(value),
  submit(f, value) {
    const chosen = picked(value)
    if (!chosen.length && f.required) return { error: `${f.label} is required` }
    return { value: chosen }
  },
}
