// Generative UI cards: the interfaces the agent draws with its generate_ui tool, as json-render specs
// made only of parts (the server expands components first). This module lays them out in the
// transcript without loading json-render; render.ts draws them.

import { type Rect, wrap } from "tui"

import { renderMarkdown } from "../markdown.ts"

type UiCard = {
  // The id the agent gave it, or "call-<tool call id>" for a one-off.
  id: string
  title: string
  spec: Record<string, unknown>
  // A waiting interface: the run is paused on this request until the card exits.
  requestId: string
  // What the card ended with, once its exit action ran or the run moved on.
  status: "live" | "waiting" | "done"
  // Bumped when the agent redraws the card by id; reset drops what the user entered.
  version: number
  reset: boolean
}

// The prefix that makes a card's element keys (and so its focus ids) its own.
const prefixOf = (card: UiCard) => `ui-${card.id}:`

type Element = { type?: unknown; props?: Record<string, unknown>; children?: unknown; repeat?: unknown }

// A json-render spec, as far as layout reads it.
type Spec = { root: string; elements: Record<string, unknown>; state?: Record<string, unknown> }

// The state of each card json-render runs, by card id: a live card measures with it.
const liveState = new Map<string, { spec: Spec; state: unknown; version: number }>()
const MIN_ROWS = 3
const MAX_ROWS = 40

// Props that would paint outside the theme. Tones carry color instead; drawings keep their own.
const COLOR_PROPS = ["fg", "bg", "color"]

// {"$calc": "...{{expr}}..."} anywhere in a prop: the calc function (functions.ts) over the
// card's whole state, so it updates as the user changes a bound control.
function calcs(value: unknown, depth = 0): unknown {
  if (depth > 20 || value === null || typeof value !== "object") return value
  if (Array.isArray(value)) return value.map((item) => calcs(item, depth + 1))
  const record = value as Record<string, unknown>
  if (typeof record.$calc === "string" && Object.keys(record).length === 1) {
    return { $computed: "calc", args: { source: record.$calc, state: { $state: "" } } }
  }
  const out: Record<string, unknown> = {}
  for (const [key, item] of Object.entries(record)) out[key] = calcs(item, depth + 1)
  return out
}

// The spec as this card draws it: element keys made unique to the card, so two cards in one
// frame never share a focus id, colors left to the theme, and $calc props made computed.
function prepareSpec(raw: Record<string, unknown>, prefix: string): Spec {
  const elements = (raw.elements ?? {}) as Record<string, Element>
  const renamed: Record<string, unknown> = {}
  const name = (key: unknown) => `${prefix}${String(key)}`
  for (const [key, element] of Object.entries(elements)) {
    const props = calcs({ ...(element.props ?? {}) }) as Record<string, unknown>
    if (element.type !== "Canvas") {
      for (const prop of COLOR_PROPS) {
        delete props[prop]
      }
    }
    const children = Array.isArray(element.children) ? element.children.map(name) : []
    renamed[name(key)] = { ...element, props, children }
  }
  return { root: name(raw.root), elements: renamed, state: (raw.state ?? {}) as Record<string, unknown> }
}

function pointer(state: unknown, path: unknown): unknown {
  if (typeof path !== "string") {
    return undefined
  }
  let value = state
  for (const part of path.split("/").slice(1)) {
    if (value === null || typeof value !== "object") {
      return undefined
    }
    value = (value as Record<string, unknown>)[part.replace(/~1/g, "/").replace(/~0/g, "~")]
  }
  return value
}

// How many rows an element takes at `columns`, as json-render's measureNode lays it out, except
// that what would stretch to fill a screen gets a size that sits in a chat instead.
function measure(spec: Spec, key: string, columns: number, state: unknown, depth = 0): number {
  const element = (spec.elements as Record<string, Element>)[key]
  if (element === undefined || depth > 40) {
    return 0
  }
  const props = element.props ?? {}
  const size = props.size
  if (typeof size === "number" && Number.isInteger(size) && size > 0) {
    return size
  }
  const label = typeof props.label === "string" && props.label ? 1 : 0
  const count = (value: unknown) => (Array.isArray(value) ? value.length : 0)
  const content = typeof props.content === "string" ? props.content : ""
  switch (element.type) {
    case "Dialog":
      return 0
    case "Stack":
      return measureStack(spec, element, columns, state, depth)
    case "Text":
      return Math.max(1, content.split("\n").flatMap((line) => (props.wrap === false ? [line] : wrap(line, Math.max(1, columns)))).length)
    case "Markdown":
      return Math.max(1, renderMarkdown(content || " ", Math.max(1, columns)).length)
    case "Input":
    case "Meter":
    case "Slider":
    case "Rating":
    case "Segmented":
      return label + 1
    case "Toggle":
    case "Badge":
    case "Divider":
    case "Steps":
      return 1
    case "Stat":
      return label + 1 + (props.delta || props.caption ? 1 : 0)
    case "Callout":
      return Math.max(1, wrap(content, Math.max(1, columns - 2)).length)
    case "Textarea":
      return Math.max(3, label + Math.min(8, Math.max(1, String(props.value ?? "").split("\n").length)))
    case "Button":
      return 1
    case "Sparkline":
      return label + 3
    case "Chart":
    case "Canvas":
      return 8
    case "Listbox":
    case "CheckboxGroup":
      return label + Math.max(1, Math.min(8, count(props.items)))
    case "Table":
      return label + 1 + Math.max(1, Math.min(10, count(props.rows)))
    case "ScrollArea": {
      const lines = Array.isArray(props.lines) ? props.lines.length : content.split("\n").length
      return label + Math.max(1, Math.min(10, lines))
    }
    case "Tabs": {
      const children = Array.isArray(element.children) ? element.children.map(String) : []
      return label + 2 + Math.max(0, ...children.map((child) => measure(spec, child, columns, state, depth + 1)))
    }
    default:
      return 1
  }
}

function measureStack(spec: Spec, element: Element, columns: number, state: unknown, depth: number): number {
  const props = element.props ?? {}
  const cell = (value: unknown) => Math.max(0, Math.floor(Number(value)) || 0)
  const padding = Array.isArray(props.padding) ? [cell(props.padding[0]), cell(props.padding[1])] : [cell(props.padding), cell(props.padding)]
  const border = typeof props.border === "string" || (typeof props.title === "string" && props.title !== "")
  const chromeRows = padding[0] * 2 + (border ? 2 : 0)
  const inner = Math.max(1, columns - padding[1] * 2 - (border ? 2 : 0))
  const gap = cell(props.gap)
  // A repeated child stands in the flow once per item of its state array, as json-render expands it.
  const elements = spec.elements as Record<string, Element>
  const children = (Array.isArray(element.children) ? element.children.map(String) : []).flatMap((child) => {
    const node = elements[child]
    if (node === undefined || node.type === "Dialog") {
      return []
    }
    const repeat = node.repeat as { statePath?: unknown } | undefined
    if (repeat === undefined) {
      return [child]
    }
    const items = pointer(state, repeat.statePath)
    return Array.from({ length: Array.isArray(items) ? items.length : 0 }, () => child)
  })
  if (!children.length) {
    return chromeRows
  }
  if (props.direction === "horizontal") {
    const share = Math.max(1, Math.floor((inner - gap * (children.length - 1)) / children.length))
    return chromeRows + Math.max(...children.map((child) => measure(spec, child, share, state, depth + 1)))
  }
  const heights = children.map((child) => measure(spec, child, inner, state, depth + 1))
  return chromeRows + heights.reduce((sum, value) => sum + value, 0) + gap * (children.length - 1)
}

// The rows the card takes in the transcript at `columns`: the interface, then a blank row.
function cardHeight(card: UiCard, columns: number) {
  // A live card measures with its current state, so a list that grows makes the card taller.
  const found = liveState.get(card.id)
  const current = found !== undefined && found.version === card.version ? found : undefined
  const spec = current?.spec ?? prepareSpec(card.spec, "")
  const state = current !== undefined ? current.state : spec.state
  return Math.max(MIN_ROWS, Math.min(MAX_ROWS, measure(spec, String(spec.root), Math.max(1, columns), state)))
}

// Where a card lands on screen, and the transcript rows it may draw in.
type Placement = { card: UiCard; rect: Rect; clip: { top: number; bottom: number } }

export { cardHeight, liveState, measure, prefixOf, prepareSpec }
export type { Placement, Spec, UiCard }
