// An intentionally small declarative UI experiment. Specs are data, never code.
import { type Frame, text, truncate, widthOf } from "tui"

export type SliderSpec = { label: string; min: number; max: number; step: number; value: number; unit?: string }

export function adjustSlider(spec: SliderSpec, direction: number): SliderSpec {
  const next = Number((spec.value + Math.sign(direction) * spec.step).toPrecision(15))
  const value = Math.max(spec.min, Math.min(spec.max, next))
  return { ...spec, value }
}

export function drawSlider(frame: Frame, x: number, y: number, width: number, spec: SliderSpec, focused: boolean) {
  const clip = { x, y, columns: Math.max(0, width), rows: 1 }
  const value = `${spec.value}${spec.unit ?? ""}`
  const label = `${focused ? "›" : " "} ${spec.label} `
  const valueWidth = widthOf(value)
  const labelWidth = Math.max(0, Math.min(widthOf(label), width - valueWidth - 2))
  const visibleLabel = truncate(label, labelWidth, "")
  const trackWidth = Math.max(0, width - labelWidth - valueWidth - 2)
  const ratio = spec.max > spec.min ? Math.max(0, Math.min(1, (spec.value - spec.min) / (spec.max - spec.min))) : 0
  const filled = Math.round(trackWidth * ratio)
  text(frame, x, y, visibleLabel, { fg: focused ? "#7aa2ff" : "#a1a1a1", bold: focused }, clip)
  text(frame, x + labelWidth, y, "━".repeat(filled) + "─".repeat(trackWidth - filled), { fg: "#7aa2ff" }, clip)
  text(frame, x + labelWidth + trackWidth, y, `  ${value}`, { fg: "#ededed" }, clip)
}
