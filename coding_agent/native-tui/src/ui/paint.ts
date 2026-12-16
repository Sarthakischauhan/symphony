// How Symphony's own parts look: the theme's colors, the tone gradients, number formats, and
// drawing a styled row into a part's rect.

import { type Frame, type Rect, text } from "tui"

import { colors } from "../palette.ts"
import type { Row, Style } from "../text.ts"

const INK = "#0b0b0f"
const TRACK = "#34343c"
const SEGMENT = "#222229"

function channels(hex: string) {
  const n = parseInt(hex.slice(1), 16)
  return [(n >> 16) & 255, (n >> 8) & 255, n & 255]
}

function mix(a: string, b: string, t: number) {
  const x = channels(a)
  const y = channels(b)
  const part = (i: number) => Math.round(x[i] + (y[i] - x[i]) * Math.max(0, Math.min(1, t))).toString(16).padStart(2, "0")
  return `#${part(0)}${part(1)}${part(2)}`
}

function gradient(stops: string[], t: number) {
  if (stops.length === 1) return stops[0]
  const scaled = Math.max(0, Math.min(1, t)) * (stops.length - 1)
  const i = Math.min(stops.length - 2, Math.floor(scaled))
  return mix(stops[i], stops[i + 1], scaled - i)
}

const vivid = (hex: string) => mix(hex, "#ffffff", 0.18)

// json-render's tone names and Symphony's mean the same colors.
function toneName(tone: unknown) {
  const name = typeof tone === "string" ? tone : ""
  return name === "destructive" ? "danger" : name === "warning" ? "warn" : name
}

function toneColor(tone: unknown, fallback = colors.accent as string): string {
  switch (toneName(tone)) {
    case "primary": return vivid(colors.accent)
    case "success": return vivid(colors.string)
    case "warn": return vivid(colors.number)
    case "danger": return vivid(colors.keyword)
    case "info": return vivid(colors.function)
    case "muted": return colors.subtext
  }
  return fallback
}

function toneStops(tone: unknown): string[] {
  switch (toneName(tone)) {
    case "success": return [colors.tag, vivid(colors.string), "#c3f584"]
    case "warn": return [colors.type, vivid(colors.number), "#ff8a5b"]
    case "danger": return [vivid(colors.number), vivid(colors.keyword), "#ff4d8d"]
    case "info": return [colors.function, vivid(colors.attribute), vivid(colors.tag)]
    case "muted": return [colors.muted, colors.subtext]
  }
  return [vivid(colors.function), vivid(colors.accent), "#ff6ac1"]
}

function gradientText(value: string, stops: string[], style: Style = {}): Row {
  const chars = Array.from(value)
  return chars.map((ch, i) => ({ text: ch, style: { ...style, fg: gradient(stops, chars.length > 1 ? i / (chars.length - 1) : 0) } }))
}

function compact(n: number) {
  return Number.isInteger(n) ? String(n) : String(Number(n.toFixed(2)))
}

function withUnit(n: number, unit: string) {
  return !unit ? compact(n) : /^[A-Za-z]/.test(unit) ? `${compact(n)} ${unit}` : `${compact(n)}${unit}`
}

const str = (value: unknown, fallback = "") => (typeof value === "string" ? value : typeof value === "number" ? String(value) : fallback)
const num = (value: unknown, fallback: number) => (typeof value === "number" && Number.isFinite(value) ? value : fallback)

// One row of styled text at the top of `rect`, cut at its right edge. Returns where it ended.
function drawRow(frame: Frame, rect: Rect, row: Row, dy = 0) {
  if (dy >= rect.rows || rect.columns <= 0) return rect.x
  const clip = { x: rect.x, y: rect.y + dy, columns: rect.columns, rows: 1 }
  let at = rect.x
  for (const part of row) {
    at = text(frame, at, rect.y + dy, part.text, {
      fg: (part.style.fg ?? colors.foreground) as `#${string}`,
      bg: (part.style.bg ?? colors.background) as `#${string}`,
      bold: part.style.bold,
    }, clip)
  }
  return at
}

// A label row above a part's body, as json-render's own inputs draw theirs.
function labelled(frame: Frame, rect: Rect, label: unknown): Rect {
  const name = str(label)
  if (!name || rect.rows < 2) return rect
  drawRow(frame, rect, [{ text: name, style: { fg: colors.muted } }])
  return { x: rect.x, y: rect.y + 1, columns: rect.columns, rows: rect.rows - 1 }
}

export { compact, drawRow, gradient, gradientText, INK, labelled, mix, num, SEGMENT, str, toneColor, toneStops, TRACK, vivid, withUnit }
