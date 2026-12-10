// What every widget component shares: the contracts a component implements, and the colors,
// gradients and number formats they draw with. A new component is one file that exports a
// DisplayKind or a ControlKind, plus one line in registry.ts.

import { text, type Scope, type Value } from "../expr.ts"
import { colors } from "../palette.ts"
import type { Row, Style } from "../text.ts"

export type Raw = Record<string, unknown>

// A display block after its component parsed it: the component's own data, kept as a record.
export type Block = { type: string; data: Raw }

export type Ctx = { scope: Scope; width: number }

// card: boxed and packed side by side; inline: flows along one line; line: full-width rows.
export type Layout = "card" | "inline" | "line"

export type Drawn = { rows: Row[]; title: string; color: string }

export type DisplayKind = {
  layout: Layout
  parse(raw: Raw): Raw | null
  render(data: Raw, ctx: Ctx): Drawn
}

export type Option = { label: string; value: string }
export type Field = { id: string; label: string; type: string; required: boolean; options: Option[]; placeholder: string; min: number; max: number; step: number; default: unknown; tone: string; unit: string }
export type FieldValue = string | boolean | string[]
export type FieldState = { focused: boolean; cursor: number; width: number }
export type Submitted = { value?: unknown; skip?: boolean; error?: string }

export type ControlKind = {
  // Edited by typing: printable keys and Backspace go to its text.
  typed: boolean
  needsOptions: boolean
  initial(field: Field): FieldValue
  render(field: Field, value: FieldValue, state: FieldState): Row
  // ←/→: the new value, and where the option cursor is.
  move(field: Field, value: FieldValue, step: number, cursor: number): { value: FieldValue; cursor: number }
  // Space.
  toggle(field: Field, value: FieldValue, cursor: number): FieldValue
  scope(field: Field, value: FieldValue): Value
  submit(field: Field, value: FieldValue): Submitted
  hint: string
}

export const INK = "#0b0b0f"
export const TRACK = "#34343c"
export const SEGMENT = "#222229"

export const str = (value: unknown, fallback = "") => (typeof value === "string" ? value : fallback)
export const finite = (value: unknown, fallback: number) => (typeof value === "number" && Number.isFinite(value) ? value : fallback)
export const tagged = (value: unknown) => (typeof value === "number" || typeof value === "string" ? value : null)

function channels(hex: string) {
  const n = parseInt(hex.slice(1), 16)
  return [(n >> 16) & 255, (n >> 8) & 255, n & 255]
}

export function mix(a: string, b: string, t: number) {
  const x = channels(a)
  const y = channels(b)
  const part = (i: number) => Math.round(x[i] + (y[i] - x[i]) * Math.max(0, Math.min(1, t))).toString(16).padStart(2, "0")
  return `#${part(0)}${part(1)}${part(2)}`
}

export function gradient(stops: string[], t: number) {
  if (stops.length === 1) return stops[0]
  const scaled = Math.max(0, Math.min(1, t)) * (stops.length - 1)
  const i = Math.min(stops.length - 2, Math.floor(scaled))
  return mix(stops[i], stops[i + 1], scaled - i)
}

export const vivid = (hex: string) => mix(hex, "#ffffff", 0.18)

export function toneColor(tone: string, fallback = colors.accent as string): string {
  if (/^#[0-9a-fA-F]{6}$/.test(tone)) return tone
  switch (tone) {
    case "primary": return vivid(colors.accent)
    case "success": return vivid(colors.string)
    case "warn": return vivid(colors.number)
    case "danger": return vivid(colors.keyword)
    case "info": return vivid(colors.function)
    case "muted": return colors.subtext
  }
  return fallback
}

export function toneStops(tone: string): string[] {
  switch (tone) {
    case "success": return [colors.tag, vivid(colors.string), "#c3f584"]
    case "warn": return [colors.type, vivid(colors.number), "#ff8a5b"]
    case "danger": return [vivid(colors.number), vivid(colors.keyword), "#ff4d8d"]
    case "info": return [colors.function, vivid(colors.attribute), vivid(colors.tag)]
    case "muted": return [colors.muted, colors.subtext]
    case "":
    case "default":
    case "primary": return [vivid(colors.function), vivid(colors.accent), "#ff6ac1"]
  }
  const base = toneColor(tone)
  return [mix(base, colors.background, 0.35), base, mix(base, "#ffffff", 0.35)]
}

export function gradientText(value: string, stops: string[], style: Style = {}): Row {
  const chars = Array.from(value)
  return chars.map((ch, i) => ({ text: ch, style: { ...style, fg: gradient(stops, chars.length > 1 ? i / (chars.length - 1) : 0) } }))
}

export function bar(width: number, ratio: number, stops: string[], full: string, empty: string, emptyColor = TRACK): Row {
  const filled = Math.round(Math.max(0, Math.min(1, ratio)) * width)
  const row: Row = []
  for (let i = 0; i < width; i++) {
    row.push(i < filled ? { text: full, style: { fg: gradient(stops, width > 1 ? i / (width - 1) : 1) } } : { text: empty, style: { fg: emptyColor } })
  }
  return row
}

export function compact(n: number) {
  return Number.isInteger(n) ? String(n) : String(Number(n.toFixed(2)))
}

export function withUnit(n: number, unit: string) {
  return !unit ? compact(n) : /^[A-Za-z]/.test(unit) ? `${compact(n)} ${unit}` : `${compact(n)}${unit}`
}

export function toneOf(data: Raw, scope: Scope) {
  const tone = str(data.tone)
  return tone.includes("{{") ? text(tone, scope) : tone
}
