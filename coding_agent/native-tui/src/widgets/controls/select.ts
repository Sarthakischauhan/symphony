// One choice from a list, stepped through with ←/→.
import { colors } from "../../palette.ts"
import { toneColor, type ControlKind } from "../kit.ts"

export const select: ControlKind = {
  typed: false,
  needsOptions: true,
  hint: "←→ choose",
  initial: (f) => (f.options.some((o) => o.value === f.default) ? String(f.default) : f.options[0].value),
  render(f, value, { focused }) {
    const index = f.options.findIndex((o) => o.value === value)
    const arrows = { fg: focused ? toneColor(f.tone) : colors.muted, bold: true }
    return [
      { text: "‹ ", style: arrows },
      { text: f.options[index]?.label ?? "", style: { fg: toneColor(f.tone), bold: true } },
      { text: " ›", style: arrows },
      { text: `   ${index + 1}/${f.options.length}`, style: { fg: colors.muted } },
    ]
  },
  move(f, _value, step, cursor) {
    const next = (cursor + step + f.options.length) % f.options.length
    return { value: f.options[next].value, cursor: next }
  },
  toggle: (_f, value) => value,
  scope: (_f, value) => String(value),
  submit: (_f, value) => ({ value: String(value) }),
}
