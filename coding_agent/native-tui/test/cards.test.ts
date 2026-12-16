import assert from "node:assert/strict"
import { test } from "node:test"

import { cardHeight, measure, prepareSpec } from "../src/ui/cards.ts"
import { createState } from "../src/state.ts"

const spec = {
  root: "root",
  state: { items: [{ id: "1" }, { id: "2" }, { id: "3" }] },
  elements: {
    root: { type: "Stack", props: { border: "rounded", padding: 1, gap: 1, bg: "#ff00ff" }, children: ["title", "list", "go"] },
    title: { type: "Text", props: { content: "Pick one", fg: "#00ff00", tone: "success" }, children: [] },
    list: { type: "Text", props: { content: { $item: "id" } }, children: [], repeat: { statePath: "/items" } },
    go: { type: "Button", props: { label: "Go" }, children: [] },
  },
}

test("a card is as tall as json-render lays its spec out, repeated children included", () => {
  // Border 2, padding 2, title 1, three repeated rows, the button, and a gap between each of the five.
  assert.equal(measure(prepareSpec(spec, ""), "root", 80, spec.state), 2 + 2 + 1 + 3 + 1 + 4)
  assert.equal(cardHeight({ id: "c", title: "t", spec, requestId: "", status: "live", version: 0, reset: false }, 80), 13)
})

test("cards keep their element keys to themselves and leave color to the theme", () => {
  const prepared = prepareSpec(spec, "card1:")
  assert.equal(prepared.root, "card1:root")
  const root = prepared.elements["card1:root"] as { props: Record<string, unknown>; children: string[] }
  assert.deepEqual(root.children, ["card1:title", "card1:list", "card1:go"])
  assert.equal(root.props.bg, undefined)
  const title = prepared.elements["card1:title"] as { props: Record<string, unknown> }
  assert.deepEqual(title.props, { content: "Pick one", tone: "success" })
})

test("Symphony's parts measure as json-render lays them out", () => {
  const parts = {
    root: "root",
    elements: {
      root: { type: "Stack", children: ["slider", "toggle", "stat", "steps"] },
      slider: { type: "Slider", props: { label: "Replicas", min: 1, max: 9 } },
      toggle: { type: "Toggle", props: { label: "Canary" } },
      stat: { type: "Stat", props: { label: "Cost", value: "$40", delta: "+3%" } },
      steps: { type: "Steps", props: { items: [{ label: "Build", status: "done" }] } },
    },
  }
  assert.equal(measure(prepareSpec(parts, ""), "root", 60, {}), 2 + 1 + 3 + 1)
})

test("ui events put a card in the chat in place of the tool row, and a waiting one takes the answer", () => {
  const presenter = createState()
  presenter.startTurn("deploy it")
  const args = { title: "Deploy to", spec, wait: true }
  presenter.handle("tool_execution_started", { tool_call_id: "call_1", tool_name: "generate_ui", arguments: args })
  presenter.handle("ui_shown", { id: "call-call_1", title: "Deploy to", spec, wait: true, tool_call_id: "call_1" })
  presenter.handle("question_asked", { tool_call_id: "call_1", request_id: "req_9", question: "Deploy to", ui_id: "call-call_1", ui_spec: spec })
  const card = presenter.state.cards.get("call-call_1")
  assert.ok(card)
  assert.equal(card.requestId, "req_9")
  assert.equal(card.status, "waiting")
  assert.equal(presenter.state.question, null)
  assert.equal(presenter.state.focusCard, card)
  const items = presenter.state.process?.items.map((item) => item.kind)
  assert.deepEqual(items?.filter((kind) => kind !== "thinking").slice(-1), ["ui"])
  assert.ok(!items?.includes("tool"))
})

test("an interface kept by id is redrawn in place and closed by remove", () => {
  const presenter = createState()
  presenter.startTurn("tune it")
  presenter.handle("ui_shown", { id: "tuner", title: "Tuner", spec })
  presenter.handle("ui_shown", { id: "tuner", title: "Tuner", spec, reset: true })
  const card = presenter.state.cards.get("tuner")
  assert.ok(card)
  assert.equal(card.version, 1)
  assert.equal(card.reset, true)
  assert.equal(presenter.state.process?.items.filter((item) => item.kind === "ui").length, 1)
  presenter.handle("ui_removed", { id: "tuner" })
  assert.equal(card.status, "done")
})

test("resumed history draws generate_ui calls from their expanded specs", () => {
  const presenter = createState()
  const record = (id: string, args: Record<string, unknown>, result: string) => ({
    kind: "tool",
    record: { call_id: id, tool_name: "generate_ui", arguments: args, result, status: "done", ui: spec },
  })
  presenter.loadHistory([
    record("c1", { title: "Pick", spec: {}, wait: true }, '{"result":"a","state":{"items":[]}}'),
    record("c2", { title: "Tuner", spec: {}, id: "tuner" }, "Interface tuner is live"),
  ] as never, "s1")
  const one = presenter.state.cards.get("call-c1")
  const kept = presenter.state.cards.get("tuner")
  assert.equal(one?.status, "done")
  assert.deepEqual(one?.spec.state, { items: [] })
  assert.equal(kept?.status, "live")
  assert.ok(!presenter.state.entries.some((entry) => entry.kind === "tool"))
})

test("$calc props become live computed values over the card's state", async () => {
  const { FUNCTIONS } = await import("../src/ui/functions.ts")
  const prepared = prepareSpec({ root: "a", elements: { a: { type: "Stat", props: { value: { $calc: "${{replicas * 38}}/mo" } } } } }, "")
  const value = (prepared.elements.a as { props: { value: { $computed: string; args: { source: string } } } }).props.value
  assert.equal(value.$computed, "calc")
  assert.equal(FUNCTIONS.calc({ source: value.args.source, state: { replicas: 5 } }), "$190/mo")
  assert.equal(FUNCTIONS.calc({ source: "{{replicas > 4}}", state: { replicas: 5 } }), true)
})

test("a card redrawn by id keeps what the user set, unless it resets", async () => {
  const { createTestApp } = await import("tui")
  const { drawCards } = await import("../src/ui/render.ts")
  const { liveState } = await import("../src/ui/cards.ts")
  const slider = { root: "s", state: { replicas: 3 }, elements: { s: { type: "Slider", props: { min: 1, max: 9, value: { $bindState: "/replicas" } }, children: [] } } }
  const card = { id: "redraw", title: "T", spec: slider, requestId: "", status: "live" as const, version: 0, reset: false }
  const hooks = { changed: () => {}, exited: () => {}, sent: () => {} }
  const app = createTestApp({ columns: 60, rows: 4, view: (frame) => drawCards(frame, [{ card, rect: { x: 0, y: 0, columns: 60, rows: 2 }, clip: { top: 0, bottom: 4 } }], hooks) })
  app.settle()
  app.frame.focused = app.frame.focusables[0].id
  app.press("right")
  app.settle()
  const redraw = () => {
    app.frame.redraw()
    app.settle()
  }
  card.version++
  redraw()
  assert.deepEqual(liveState.get("redraw")?.state, { replicas: 4 })
  assert.match(app.screen()[0], / 4 {3}1–9/)
  card.version++
  card.reset = true
  redraw()
  assert.deepEqual(liveState.get("redraw")?.state, { replicas: 3 })
})
