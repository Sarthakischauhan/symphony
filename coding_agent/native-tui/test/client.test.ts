import assert from "node:assert/strict"
import { readFileSync } from "node:fs"
import { test } from "node:test"

import { createTestApp } from "tui"

import { adjustSlider, drawSlider } from "../src/generative.ts"
import { renderMarkdown } from "../src/markdown.ts"
import { createState } from "../src/state.ts"
import { draw, type ViewModel } from "../src/view.ts"

const LOGO = [
  " ███████╗██╗   ██╗███╗   ███╗██████╗ ██╗  ██╗ ██████╗ ███╗   ██╗██╗   ██╗",
  " ██╔════╝╚██╗ ██╔╝████╗ ████║██╔══██╗██║  ██║██╔═══██╗████╗  ██║╚██╗ ██╔╝",
  " ███████╗ ╚████╔╝ ██╔████╔██║██████╔╝███████║██║   ██║██╔██╗ ██║ ╚████╔╝ ",
  " ╚════██║  ╚██╔╝  ██║╚██╔╝██║██╔═══╝ ██╔══██║██║   ██║██║╚██╗██║  ╚██╔╝  ",
  " ███████║   ██║   ██║ ╚═╝ ██║██║     ██║  ██║╚██████╔╝██║ ╚████║   ██║   ",
  " ╚══════╝   ╚═╝   ╚═╝     ╚═╝╚═╝     ╚═╝  ╚═╝ ╚═════╝ ╚═╝  ╚═══╝   ╚═╝   ",
]

function screen(model: ViewModel, columns = 112, rows = 34) {
  const app = createTestApp({ columns, rows, view: (frame) => void draw(frame, model) })
  return app.screen()
}

function viewModel(presenter: ReturnType<typeof createState>): ViewModel {
  return {
    state: presenter.state,
    workspace: "~/demo",
    welcome: { version: "0.0.15", agents_md: false, skills: 8, plugins: 0, personality: "direct", art: LOGO, model: "local:web-test", context_limit: null },
    recent: [],
    tipIndex: 10,
    scroll: 0,
    composerRows: 1,
    now: 0,
    menu: null,
    queued: [],
    branch: "",
    dirty: false,
  }
}

test("generative slider adjusts within its bounds and draws its value", () => {
  const spec = { label: "Traffic", min: 0, max: 100, step: 5, value: 100, unit: "%" }
  assert.equal(adjustSlider(spec, 1).value, 100)
  assert.equal(adjustSlider(spec, -1).value, 95)
  assert.equal(adjustSlider({ ...spec, value: 0 }, -1).value, 0)
  const app = createTestApp({ columns: 40, rows: 2, view: (frame) => drawSlider(frame, 0, 0, 30, spec, true) })
  assert.match(app.screen()[0], /Traffic.*100%/)
})

test("generative slider preserves fractional steps and exact bounds", () => {
  const spec = { label: "Small", min: 0, max: 0.000000025, step: 0.00000001, value: 0 }
  assert.equal(adjustSlider(spec, 1).value, 0.00000001)
  assert.equal(adjustSlider({ ...spec, value: 0.00000002 }, 1).value, spec.max)
  const decimal = { ...spec, max: 1, step: 0.1, value: 0.2 }
  assert.equal(adjustSlider(decimal, 1).value, 0.3)
})

test("generative slider positions unicode labels by terminal width and retains values in narrow layouts", () => {
  const spec = { label: "流量", min: 0, max: 100, step: 5, value: 50, unit: "%" }
  const app = createTestApp({ columns: 30, rows: 2, view: (frame) => drawSlider(frame, 0, 0, 16, spec, true) })
  assert.match(app.screen()[0], /流量.*50%/)
  const narrow = createTestApp({ columns: 15, rows: 2, view: (frame) => drawSlider(frame, 0, 0, 8, spec, true) })
  assert.match(narrow.screen()[0], /50%/)
})

test("markdown renders as Rich does", () => {
  const rows = renderMarkdown("# Title\n\n- one\n- two\n\n1. x\n\n> quote", 20).map((row) => row.map((part) => part.text).join("").trimEnd())
  assert.deepEqual(rows, ["       Title", "", " • one", " • two", "", " 1 x", "", "▌ quote"])
  const code = renderMarkdown("```python\nprint('hi')\n```", 20)
  assert.equal(code.length, 3)
  assert.equal(code[1].map((part) => part.text).join("").trimEnd(), " print('hi')")
})

test("the start screen shows the card, the facts and a tip", () => {
  const presenter = createState()
  presenter.state.model = "local:web-test"
  const lines = screen(viewModel(presenter))
  assert.equal(lines[1].trim(), "web-test")
  assert.match(lines[3], /^ {3}╭─+╮$/)
  assert.match(lines[11], /coding agent · v0\.0\.15/)
  assert.match(lines[13], /○ no AGENTS\.md {3}● 8 skills {3}○ 0 plugins {3}● direct personality/)
  assert.match(lines[17], /tip {2}symphony doctor finds and fixes setup problems/)
  assert.match(lines[30], /^ {3}│ +│$/)
  assert.match(lines[33], /~\/demo +\| +context unknown +\$0\.00$/)
})

test("a recorded run draws the transcript the Textual interface draws", () => {
  const presenter = createState()
  presenter.state.model = "local:web-test"
  presenter.startTurn("write a file")
  const events = JSON.parse(readFileSync(new URL("./fixtures/write-approval.events.json", import.meta.url), "utf8")) as [string, Record<string, unknown>][]
  const approval = events.findIndex(([name]) => name === "question_asked")
  for (const [name, payload] of events.slice(0, approval + 1)) {
    presenter.handle(name, payload)
  }
  let lines = screen(viewModel(presenter))
  assert.equal(lines[3], "   >  write a file")
  assert.equal(lines[5], "      Write web-result.txt")
  assert.match(lines[20], /^ {3}╭─ Write ─+╮$/)
  assert.match(lines[21], /Overwrite existing file\? {2}10 bytes/)
  assert.match(lines[22], /┃ web-result\.txt/)
  assert.match(lines[24], /Allow once {4}just this call/)
  assert.match(lines[33], /^ {3}paused +\| +~\/demo +\| +context unknown +↵ approve {3}↑↓ choose {3}esc deny$/)

  presenter.state.question = null
  for (const [name, payload] of events.slice(approval + 1)) {
    presenter.handle(name, payload)
  }
  presenter.endTurn()
  lines = screen(viewModel(presenter))
  assert.match(lines[5], /^ {6}\w+ for 0s$/)
  assert.equal(lines[7], "      Web task completed")
  assert.match(lines[9], /^ {6}✓ {2}0s \(↑~1\.7k ↓~37\) · 2 model calls · 1 tool call$/)
})
