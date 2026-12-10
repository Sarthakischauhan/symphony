import assert from "node:assert/strict"
import { test } from "node:test"

import type { Key } from "tui"

import { evaluate, text } from "../src/expr.ts"
import { createState } from "../src/state.ts"
import { frameWidget } from "../src/widgets/frame.ts"
import { CONTROLS, DISPLAYS } from "../src/widgets/registry.ts"
import { actionMessage, createWidget, submission, updateWidget, widgetKey, widgetScope, type Widget } from "../src/widgets/widget.ts"

function key(name: string, extra: Partial<Key> = {}): Key {
  const base = { name, text: "", base: name, event: "press", ctrl: false, alt: false, shift: false, alone: true }
  return { ...base, ...extra } as Key
}
const press = (widget: Widget, ...names: string[]) => names.map((name) => widgetKey(widget, key(name)))
const type = (widget: Widget, value: string) => Array.from(value).forEach((ch) => widgetKey(widget, key("char", { text: ch, base: ch })))
const screen = (widget: Widget, focused = true, width = 100) => frameWidget(widget, width, focused).rows.map((row) => row.map((part) => part.text).join(""))

const ROLLOUT = {
  id: "rollout", title: "Rollout", actions: [{ id: "apply", label: "Apply" }],
  blocks: [
    { type: "stat", label: "Cost", value: "${{replicas * 38}}/mo", delta: "+{{replicas - 4}} pods", tone: "success" },
    { type: "meter", label: "Exposure", value: "{{canary}}", min: 0, max: 100, unit: "%", tone: "{{canary > 50 ? 'danger' : 'info'}}" },
    { type: "badge", text: "{{upper(region)}}" }, { type: "steps", items: [{ label: "Plan", status: "done" }, { label: "Ship", status: "active" }] },
  ],
  fields: [
    { id: "replicas", label: "Replicas", type: "slider", min: 1, max: 16, step: 1, default: 4, unit: "pods" },
    { id: "canary", label: "Canary", type: "slider", min: 5, max: 100, step: 5, default: 20 },
    { id: "region", label: "Region", type: "segmented", options: [{ label: "US", value: "us" }, { label: "EU", value: "eu" }] },
    { id: "rollback", label: "Auto-rollback", type: "checkbox", default: true },
    { id: "confidence", label: "Confidence", type: "rating", max: 5 },
    { id: "note", label: "Note", type: "text", required: false },
  ],
}

test("a widget is drawn as a card with live expressions", () => {
  const widget = createWidget(ROLLOUT)!
  const rows = screen(widget)
  assert.match(rows[0], /^╭─ ✦ Rollout ─+ ● live ─╮$/)
  assert.ok(rows.every((row) => [...row].length === 100))
  assert.ok(rows.some((row) => row.includes("$152/mo") && row.includes("20%")))
  assert.ok(rows.some((row) => row.includes("✔ Plan ── ◉ Ship")))
  assert.ok(rows.some((row) => row.includes(" ⏎ Apply ")))
  press(widget, "right", "right")
  press(widget, "down", "down", "right")
  const after = screen(widget)
  assert.ok(after.some((row) => row.includes("$228/mo")))
  assert.ok(after.some((row) => row.includes(" US   EU ") && row.includes("▌")))
  assert.ok(after.some((row) => row.includes(" EU ") && !row.includes("US-")))
  assert.equal(text("{{canary > 50 ? 'danger' : 'info'}}", widgetScope(widget)), "info")
})

test("keys edit fields and actions validate before sending", () => {
  const widget = createWidget(ROLLOUT)!
  const [effect] = press(widget, "enter")
  assert.equal(effect.kind, "action")
  assert.equal(submission(widget), null)
  assert.match(widget.error, /Confidence needs a rating/)
  assert.equal(widget.focus, 4)
  press(widget, "right", "right", "right", "up", "space", "down", "down")
  type(widget, "go now")
  widgetKey(widget, key("backspace"))
  const values = submission(widget)!
  assert.deepEqual(JSON.parse(values), { replicas: 4, canary: 20, region: "us", rollback: false, confidence: 3, note: "go no" })
  assert.equal(actionMessage(widget, widget.actions[0], values).split("\n")[0], "[widget rollout] apply · Rollout")
  press(widget, "down")
  assert.equal(widget.focus, 6)
  assert.equal(press(widget, "enter")[0].kind, "action")
  assert.equal(press(widget, "escape")[0].kind, "blur")
})

test("updates keep the user's values unless reset", () => {
  const widget = createWidget(ROLLOUT)!
  press(widget, "right")
  assert.ok(updateWidget(widget, { ...ROLLOUT, title: "Rollout v2" }, false))
  assert.equal(widget.title, "Rollout v2")
  assert.equal(widget.values.replicas, "5")
  assert.ok(updateWidget(widget, ROLLOUT, true))
  assert.equal(widget.values.replicas, "4")
})

test("widget events place cards in the transcript and generative_ui questions become widgets", () => {
  const presenter = createState()
  presenter.handle("widget_shown", { widget: { id: "w", title: "Build", blocks: [{ type: "meter", label: "Done", value: 40 }] } })
  presenter.handle("widget_shown", { widget: { id: "w", title: "Build", blocks: [{ type: "meter", label: "Done", value: 90 }] } })
  const items = presenter.state.entries.filter((entry) => entry.kind === "widget")
  assert.equal(items.length, 1)
  assert.ok(screen(presenter.state.widgets.get("w")!, false).some((row) => row.includes("90%")))
  presenter.handle("widget_removed", { id: "w" })
  assert.deepEqual(screen(presenter.state.widgets.get("w")!, false), ["◇ Build  · closed"])
  presenter.handle("question_asked", { request_id: "1", kind: "generative_ui", question: "Settings", ui: { title: "Settings", submit_label: "Save", fields: [
    { id: "name", label: "Name", type: "text" },
    { id: "tags", label: "Tags", type: "multiselect", options: [{ label: "A", value: "a" }, { label: "B", value: "b" }] },
    { id: "traffic", label: "Traffic", type: "slider", min: 0, max: 1, step: 0.3, default: 0.6 },
  ] } })
  const ask = presenter.state.question!.widget!
  assert.deepEqual(ask.actions.map((a) => a.label), ["Save", "Cancel"])
  assert.equal(ask.status, "waiting")
  type(ask, "Ada")
  press(ask, "down", "right", "space", "down", "right")
  assert.deepEqual(JSON.parse(submission(ask)!), { name: "Ada", tags: ["b"], traffic: 0.9 })
  assert.equal(createWidget({ title: "Bad", fields: [{ id: "x", type: "unknown", label: "X" }] }), null)
})

test("every registered component parses and draws", () => {
  for (const [type, kind] of Object.entries(DISPLAYS)) {
    const data = kind.parse({ type, label: "L", value: 3, values: [1, 2, 3], text: "t", content: "c", items: [{ label: "a" }] })
    assert.ok(data, type)
    assert.ok(kind.render(data!, { scope: {}, width: 30 }).rows.length, type)
  }
  assert.ok(Object.keys(CONTROLS).length >= 9)
})

test("expressions stay inside the interpreter", () => {
  const scope = { a: 4, name: "x" }
  assert.equal(evaluate("a * 2 + 1", scope), 9)
  assert.equal(evaluate("fixed(a / 3, 2)", scope), "1.33")
  assert.equal(evaluate("clamp(a, 0, 3) == 3 && !false", scope), true)
  for (const bad of ["constructor", "a.constructor", "process", "this", "eval('1')", "toString()", "a[0]", "`x`", "1 +"]) assert.equal(evaluate(bad, scope), null, bad)
  assert.equal(text("{{nope}} left", scope), "— left")
})
