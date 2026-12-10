import assert from "node:assert/strict"
import { readFileSync } from "node:fs"
import { test } from "node:test"

import { createTestApp } from "tui"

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
    focus: null,
    reveal: false,
  }
}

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
