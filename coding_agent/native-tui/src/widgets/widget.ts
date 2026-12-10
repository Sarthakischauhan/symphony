// A live widget: what an agent declared (blocks, fields, actions), what the user has set, and
// where the keyboard is inside it. Declared data only; {{expressions}} go through expr.ts.

import { type Key, matchesShortcut } from "tui"

import type { Scope } from "../expr.ts"
import type { Block, Field, FieldValue, Raw } from "./kit.ts"
import { finite, str } from "./kit.ts"
import { control, display } from "./registry.ts"

export type Action = { id: string; label: string; tone: string }
export type Status = "live" | "waiting" | "sent" | "submitted" | "cancelled" | "closed"

export type Widget = {
  id: string
  title: string
  description: string
  blocks: Block[]
  fields: Field[]
  values: Record<string, FieldValue>
  cursors: Record<string, number>
  actions: Action[]
  // The focused row: a field index, then the actions after the last field.
  focus: number
  // ask: a generative_ui question the agent is waiting on; live: a widget from the widget tool.
  mode: "live" | "ask"
  requestId: string
  status: Status
  sent: string
  error: string
}

export type Effect = { kind: "none" | "handled" | "blur" } | { kind: "action"; action: Action }

function parseFields(raw: unknown): Field[] | null {
  if (!Array.isArray(raw) || raw.length > 20) return null
  const fields: Field[] = []
  for (const item of raw) {
    if (!item || typeof item !== "object") return null
    const f = item as Raw
    const kind = control(str(f.type))
    if (typeof f.id !== "string" || typeof f.label !== "string" || kind === null) return null
    const options = Array.isArray(f.options) ? f.options.filter((o): o is { label: string; value: string } => !!o && typeof o.label === "string" && typeof o.value === "string") : []
    if (kind.needsOptions && !options.length) return null
    const rating = f.type === "rating"
    fields.push({
      id: f.id, label: f.label, type: str(f.type), required: f.required !== false, options, placeholder: str(f.placeholder),
      min: rating ? 1 : finite(f.min, 0), max: rating ? Math.max(1, Math.min(10, Math.trunc(finite(f.max, 5)))) : finite(f.max, 100),
      step: typeof f.step === "number" && f.step > 0 ? f.step : 1, default: f.default, tone: str(f.tone), unit: str(f.unit),
    })
  }
  return fields
}

function parseBlocks(raw: unknown): Block[] {
  if (!Array.isArray(raw)) return []
  const blocks: Block[] = []
  for (const item of raw.slice(0, 24)) {
    if (!item || typeof item !== "object") continue
    const kind = display(str((item as Raw).type))
    const data = kind?.parse(item as Raw) ?? null
    if (data !== null) blocks.push({ type: str((item as Raw).type), data })
  }
  return blocks
}

function parseActions(raw: unknown): Action[] {
  if (!Array.isArray(raw)) return []
  return raw
    .filter((a): a is Raw => !!a && typeof a === "object" && typeof (a as Raw).id === "string" && typeof (a as Raw).label === "string")
    .slice(0, 6)
    .map((a) => ({ id: str(a.id), label: str(a.label), tone: str(a.tone) }))
}

function cursorFor(field: Field, value: FieldValue) {
  return Math.max(0, field.options.findIndex((o) => o.value === value))
}

export function createWidget(spec: unknown, mode: "live" | "ask" = "live", requestId = ""): Widget | null {
  if (!spec || typeof spec !== "object") return null
  const s = spec as Raw
  const fields = parseFields(s.fields ?? [])
  if (fields === null) return null
  const blocks = parseBlocks(s.blocks)
  if (!fields.length && !blocks.length) return null
  if (mode === "ask" && !fields.length) return null
  let actions = parseActions(s.actions)
  if (mode === "ask") actions = [{ id: "submit", label: str(s.submit_label, "Submit") || "Submit", tone: "primary" }, { id: "cancel", label: "Cancel", tone: "muted" }]
  else if (fields.length && !actions.length) actions = [{ id: "send", label: "Send", tone: "primary" }]
  const values: Widget["values"] = Object.create(null)
  const cursors: Widget["cursors"] = Object.create(null)
  for (const f of fields) {
    values[f.id] = control(f.type)!.initial(f)
    cursors[f.id] = cursorFor(f, values[f.id])
  }
  return {
    id: str(s.id) || requestId, title: str(s.title, "Widget") || "Widget", description: str(s.description), blocks, fields, values, cursors,
    actions, focus: 0, mode, requestId, status: mode === "ask" ? "waiting" : "live", sent: "", error: "",
  }
}

// The same widget declared again: new content in place, the user's values kept unless reset.
export function updateWidget(widget: Widget, spec: unknown, reset: boolean) {
  const next = createWidget(spec, widget.mode, widget.requestId)
  if (next === null) return false
  if (!reset) {
    for (const f of next.fields) {
      const old = widget.fields.find((o) => o.id === f.id && o.type === f.type)
      if (old && Object.hasOwn(widget.values, f.id)) {
        next.values[f.id] = widget.values[f.id]
        next.cursors[f.id] = widget.cursors[f.id] ?? 0
      }
    }
  }
  Object.assign(widget, { ...next, focus: Math.min(widget.focus, next.fields.length + next.actions.length - 1), status: widget.status === "closed" ? "live" : widget.status, sent: widget.sent })
  return true
}

export function widgetScope(widget: Widget): Scope {
  const scope: Scope = Object.create(null)
  for (const f of widget.fields) scope[f.id] = control(f.type)!.scope(f, widget.values[f.id])
  return scope
}

export function interactive(widget: Widget) {
  return widget.status !== "closed" && widget.status !== "submitted" && widget.status !== "cancelled" && widget.fields.length + widget.actions.length > 0
}

// The values as JSON, or null with the widget's error set.
export function submission(widget: Widget): string | null {
  const values: Record<string, unknown> = Object.create(null)
  for (const f of widget.fields) {
    const result = control(f.type)!.submit(f, widget.values[f.id])
    if (result.error) {
      widget.error = result.error
      widget.focus = widget.fields.indexOf(f)
      return null
    }
    if (!result.skip) values[f.id] = result.value
  }
  widget.error = ""
  return JSON.stringify(values)
}

export function focusRow(widget: Widget, index: number) {
  const count = widget.fields.length + widget.actions.length
  widget.focus = count ? ((index % count) + count) % count : 0
}

export function widgetKey(widget: Widget, key: Key): Effect {
  if (matchesShortcut(key, "escape")) return { kind: "blur" }
  const primary = widget.actions[0]
  if (matchesShortcut(key, "ctrl+enter") || matchesShortcut(key, "ctrl+newline")) return primary ? { kind: "action", action: primary } : { kind: "handled" }
  if (matchesShortcut(key, "up") || matchesShortcut(key, "shift+tab")) { focusRow(widget, widget.focus - 1); return { kind: "handled" } }
  if (matchesShortcut(key, "down") || matchesShortcut(key, "tab")) { focusRow(widget, widget.focus + 1); return { kind: "handled" } }
  const field = widget.fields[widget.focus]
  if (!field) {
    const at = widget.focus - widget.fields.length
    if (matchesShortcut(key, "left") || matchesShortcut(key, "right")) {
      focusRow(widget, widget.fields.length + Math.max(0, Math.min(widget.actions.length - 1, at + (matchesShortcut(key, "left") ? -1 : 1))))
      return { kind: "handled" }
    }
    if (matchesShortcut(key, "enter") || matchesShortcut(key, "space")) return { kind: "action", action: widget.actions[at] }
    return { kind: "handled" }
  }
  const kind = control(field.type)!
  const value = widget.values[field.id]
  if (kind.typed) {
    const textValue = String(value)
    if (matchesShortcut(key, "backspace")) { widget.values[field.id] = Array.from(textValue).slice(0, -1).join(""); return { kind: "handled" } }
    if (matchesShortcut(key, "enter") && field.type === "textarea") { widget.values[field.id] = `${textValue}\n`; return { kind: "handled" } }
    if ((key.name === "char" || key.name === "paste") && !key.ctrl && !key.alt && key.text) {
      const typed = field.type === "textarea" ? key.text : key.text.replace(/[\r\n]+/g, " ")
      widget.values[field.id] = (textValue + typed).slice(0, 10_000)
      return { kind: "handled" }
    }
  } else {
    if (matchesShortcut(key, "left") || matchesShortcut(key, "right")) {
      const moved = kind.move(field, value, matchesShortcut(key, "left") ? -1 : 1, widget.cursors[field.id] ?? 0)
      widget.values[field.id] = moved.value
      widget.cursors[field.id] = moved.cursor
      return { kind: "handled" }
    }
    if (matchesShortcut(key, "space")) { widget.values[field.id] = kind.toggle(field, value, widget.cursors[field.id] ?? 0); return { kind: "handled" } }
  }
  if (matchesShortcut(key, "enter") && primary) return { kind: "action", action: primary }
  return { kind: "handled" }
}

// What the user's press sends to the agent as a chat message.
export function actionMessage(widget: Widget, action: Action, values: string) {
  return `[widget ${widget.id}] ${action.id} · ${widget.title}\n${values}`
}
