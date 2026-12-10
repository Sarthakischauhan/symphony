// One choice from a few, as adjoining pills; a select when they do not fit.
import { colors } from "../../palette.ts"
import { rowWidth, type Row } from "../../text.ts"
import { INK, SEGMENT, toneColor, type ControlKind } from "../kit.ts"
import { select } from "./select.ts"

export const segmented: ControlKind = {
  ...select,
  render(f, value, state) {
    const color = toneColor(f.tone)
    const row: Row = []
    f.options.forEach((option, i) => {
      const chosen = option.value === value
      if (i) row.push({ text: " ", style: { bg: SEGMENT } })
      row.push({ text: ` ${option.label} `, style: chosen ? { fg: INK, bg: color, bold: true } : { fg: state.focused ? colors.foreground : colors.subtext, bg: SEGMENT } })
    })
    return rowWidth(row) <= state.width ? row : select.render(f, value, state)
  },
  move(f, _value, step, cursor) {
    const next = Math.max(0, Math.min(f.options.length - 1, cursor + step))
    return { value: f.options[next].value, cursor: next }
  },
}
