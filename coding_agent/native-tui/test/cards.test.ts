import assert from "node:assert/strict"
import { test } from "node:test"

import { cardHeight, measure, prepareSpec } from "../src/cards.ts"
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
  assert.equal(cardHeight({ id: "c", title: "t", spec, requestId: "", status: "live" }, 80), 13)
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

test("show_ui events put a card in the chat, and a waiting one takes the answer instead of the composer", () => {
  const presenter = createState()
  presenter.startTurn("deploy it")
  const args = { title: "Deploy to", spec, wait: true }
  presenter.handle("tool_execution_started", { tool_call_id: "call_1", tool_name: "show_ui", arguments: args })
  presenter.handle("question_asked", { tool_call_id: "call_1", request_id: "req_9", question: "Deploy to", ui_spec: spec })
  const card = presenter.state.cards.get("call_1")
  assert.ok(card)
  assert.equal(card.requestId, "req_9")
  assert.equal(card.status, "waiting")
  assert.equal(presenter.state.question, null)
  assert.equal(presenter.state.focusCard, card)
  const items = presenter.state.process?.items.map((item) => item.kind)
  assert.deepEqual(items?.slice(-2), ["tool", "ui"])
})
