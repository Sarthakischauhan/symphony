// A checkbox drawn as an ON/OFF switch.
import { colors } from "../../palette.ts"
import { INK, SEGMENT, toneColor, type ControlKind } from "../kit.ts"

export const toggle: ControlKind = {
  typed: false,
  needsOptions: false,
  hint: "Space switch",
  initial: (f) => f.default === true,
  render(f, value) {
    const color = toneColor(f.tone || "success")
    return value === true
      ? [{ text: " ON  ", style: { fg: INK, bg: color, bold: true } }, { text: "●", style: { fg: "#ffffff", bg: color, bold: true } }, { text: " ", style: { bg: color } }]
      : [{ text: " ", style: { bg: SEGMENT } }, { text: "●", style: { fg: colors.muted, bg: SEGMENT } }, { text: "  OFF ", style: { fg: colors.muted, bg: SEGMENT } }]
  },
  move: (_f, _value, step, cursor) => ({ value: step > 0, cursor }),
  toggle: (_f, value) => value !== true,
  scope: (_f, value) => value === true,
  submit: (_f, value) => ({ value: value === true }),
}
