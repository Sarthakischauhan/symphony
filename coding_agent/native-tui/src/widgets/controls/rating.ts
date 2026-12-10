// Whole stars from 1 to max, warm gradient for the lit ones.
import { colors } from "../../palette.ts"
import type { Row } from "../../text.ts"
import { gradient, type ControlKind } from "../kit.ts"

const STAR = ["#ffd166", "#ff9f43"]

export const rating: ControlKind = {
  typed: false,
  needsOptions: false,
  hint: "←→ stars",
  initial: (f) => String(typeof f.default === "number" ? Math.max(0, Math.min(f.max, Math.round(f.default))) : 0),
  render(f, value, { focused }) {
    const stars = Number(value)
    const row: Row = []
    for (let i = 1; i <= f.max; i++) {
      const lit = i <= stars
      row.push({ text: lit ? "★" : "☆", style: { fg: lit ? gradient(STAR, f.max > 1 ? (i - 1) / (f.max - 1) : 0) : focused ? colors.subtext : "#4a4a52", bold: lit } })
      row.push({ text: " ", style: {} })
    }
    row.push({ text: stars ? ` ${stars}/${f.max}` : " not rated", style: { fg: colors.muted } })
    return row
  },
  move: (f, value, step, cursor) => ({ value: String(Math.max(1, Math.min(f.max, Number(value) + step))), cursor }),
  toggle: (_f, value) => value,
  scope: (_f, value) => Number(value),
  submit(f, value) {
    const stars = Number(value)
    if (stars >= 1) return { value: stars }
    return f.required ? { error: `${f.label} needs a rating` } : { skip: true }
  },
}
