// Symphony's input parts: Slider, Rating, Segmented and Toggle, in the look of the agent widgets
// they replace (gradient tracks, warm stars, adjoining pills, an ON/OFF switch).

import type { ComponentRenderContext } from "@json-render/tui"
import { widthOf } from "tui"

import { colors } from "../../palette.ts"
import type { Row } from "../../text.ts"
import { compact, drawRow, gradient, INK, labelled, num, SEGMENT, str, toneColor, toneStops, TRACK, withUnit } from "../paint.ts"
import { drawControl, isKey, isSpace, step } from "./control.ts"

function Slider(ctx: ComponentRenderContext) {
  const props = ctx.node.props
  const min = num(props.min, 0)
  const max = Math.max(min, num(props.max, 100))
  const by = num(props.step, 1) > 0 ? num(props.step, 1) : 1
  const unit = str(props.unit)
  const stops = toneStops(props.tone)
  const clamp = (n: number) => {
    const index = Math.round((Math.max(min, Math.min(max, n)) - min) / by)
    return Math.min(max, Number((min + index * by).toPrecision(15)))
  }
  const rect = labelled(ctx.frame, ctx.rect, props.label)
  const range = `${compact(min)}–${compact(max)}`
  const trackOf = (value: number) => Math.max(6, Math.min(36, rect.columns - widthOf(withUnit(value, unit)) - widthOf(range) - 6))
  drawControl({ ...ctx, rect }, {
    coerce: (value) => clamp(num(value, min)),
    key: (value, key) => (step(key) ? clamp(value + step(key) * by) : isKey(key, "home") ? min : isKey(key, "end") ? max : null),
    click: (value, x) => {
      const track = trackOf(value)
      return x < track ? clamp(min + (track > 1 ? x / (track - 1) : 0) * (max - min)) : null
    },
    paint: (frame, area, value, focused) => {
      const ratio = max > min ? (value - min) / (max - min) : 0
      const track = trackOf(value)
      const at = Math.round(ratio * (track - 1))
      const row: Row = []
      for (let i = 0; i < track; i++) {
        if (i === at) row.push({ text: "●", style: { fg: focused ? "#ffffff" : gradient(stops, ratio), bold: true } })
        else if (i < at) row.push({ text: "━", style: { fg: gradient(stops, track > 1 ? i / (track - 1) : 1) } })
        else row.push({ text: "─", style: { fg: TRACK } })
      }
      row.push({ text: "  ", style: {} }, { text: ` ${withUnit(value, unit)} `, style: { fg: INK, bg: gradient(stops, ratio), bold: true } },
        { text: `  ${range}`, style: { fg: colors.muted } })
      drawRow(frame, area, row)
    },
  })
}

const STAR = ["#ffd166", "#ff9f43"]

function Rating(ctx: ComponentRenderContext) {
  const max = Math.max(1, Math.min(10, Math.round(num(ctx.node.props.max, 5))))
  const rect = labelled(ctx.frame, ctx.rect, ctx.node.props.label)
  drawControl({ ...ctx, rect }, {
    coerce: (value) => Math.max(0, Math.min(max, Math.round(num(value, 0)))),
    key: (value, key) => (step(key) ? Math.max(1, Math.min(max, value + step(key))) : null),
    click: (_value, x) => (x < max * 2 ? Math.floor(x / 2) + 1 : null),
    paint: (frame, area, stars, focused) => {
      const row: Row = []
      for (let i = 1; i <= max; i++) {
        const lit = i <= stars
        row.push({ text: lit ? "★" : "☆", style: { fg: lit ? gradient(STAR, max > 1 ? (i - 1) / (max - 1) : 0) : focused ? colors.subtext : "#4a4a52", bold: lit } })
        row.push({ text: " ", style: {} })
      }
      row.push({ text: stars ? ` ${stars}/${max}` : " not rated", style: { fg: colors.muted } })
      drawRow(frame, area, row)
    },
  })
}

type Item = { value: string; label: string }

function itemsOf(value: unknown): Item[] {
  if (!Array.isArray(value)) return []
  return Array.from(value).filter((item) => item !== null && typeof item === "object")
    .map((item) => ({ value: str((item as Item).value), label: str((item as Item).label, str((item as Item).value)) }))
    .filter((item) => item.value !== "")
}

function Segmented(ctx: ComponentRenderContext) {
  const items = itemsOf(ctx.node.props.items)
  const color = toneColor(ctx.node.props.tone)
  const rect = labelled(ctx.frame, ctx.rect, ctx.node.props.label)
  const index = (value: string) => Math.max(0, items.findIndex((item) => item.value === value))
  drawControl({ ...ctx, rect }, {
    coerce: (value) => str(value, items[0]?.value ?? ""),
    key: (value, key) => (step(key) && items.length ? items[Math.max(0, Math.min(items.length - 1, index(value) + step(key)))].value : null),
    click: (_value, x) => {
      let at = 0
      for (const item of items) {
        const width = widthOf(item.label) + 2
        if (x >= at && x < at + width) return item.value
        at += width + 1
      }
      return null
    },
    paint: (frame, area, value, focused) => {
      const row: Row = []
      items.forEach((item, i) => {
        if (i) row.push({ text: " ", style: { bg: SEGMENT } })
        row.push({ text: ` ${item.label} `, style: item.value === value ? { fg: INK, bg: color, bold: true } : { fg: focused ? colors.foreground : colors.subtext, bg: SEGMENT } })
      })
      drawRow(frame, area, row)
    },
  })
}

function Toggle(ctx: ComponentRenderContext) {
  const color = toneColor(ctx.node.props.tone || "success")
  const label = str(ctx.node.props.label)
  drawControl(ctx, {
    coerce: (value) => value === true,
    key: (value, key) => (isSpace(key) || isKey(key, "enter") ? !value : isKey(key, "left") ? false : isKey(key, "right") ? true : null),
    click: (value) => !value,
    paint: (frame, area, on, focused) => {
      const row: Row = on
        ? [{ text: " ON  ", style: { fg: INK, bg: color, bold: true } }, { text: "●", style: { fg: "#ffffff", bg: color, bold: true } }, { text: " ", style: { bg: color } }]
        : [{ text: " ", style: { bg: SEGMENT } }, { text: "●", style: { fg: colors.muted, bg: SEGMENT } }, { text: "  OFF ", style: { fg: colors.muted, bg: SEGMENT } }]
      if (label) row.push({ text: ` ${label}`, style: { fg: focused ? colors.foreground : colors.subtext } })
      drawRow(frame, area, row)
    },
  })
}

export { Rating, Segmented, Slider, Toggle }
