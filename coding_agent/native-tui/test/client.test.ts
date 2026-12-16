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
    reveal: null,
    lastMax: -1,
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

test("a reader scrolled up keeps their lines when output arrives, and settled items render once", () => {
  const presenter = createState()
  for (let turn = 0; turn < 12; turn++) {
    presenter.startTurn(`question ${turn}`)
    presenter.handle("text_delta", { delta: `answer ${turn}\n\n- one\n- two` })
    presenter.handle("run_completed", {})
  }
  const model = viewModel(presenter)
  model.scroll = 10
  let layout: ReturnType<typeof draw> | null = null
  const app = createTestApp({ columns: 80, rows: 30, view: (frame) => void (layout = draw(frame, model)) })
  const before = app.screen().slice(2, 12).join("\n")
  model.scroll = layout!.scroll
  model.lastMax = layout!.maxScroll
  presenter.startTurn("a new question")
  presenter.handle("text_delta", { delta: "a new answer" })
  presenter.handle("run_completed", {})
  app.frame.redraw()
  app.settle()
  assert.equal(app.screen().slice(2, 12).join("\n"), before)
  assert.ok(layout!.scroll > 10)
})

test("text wraps instead of being cut: tables, long approval commands", () => {
  const table = renderMarkdown("| a | b |\n|---|---|\n| one | a long cell value that goes on for a while to test table wrapping |", 30)
  assert.ok(table.every((row) => row.reduce((sum, part) => sum + part.text.length, 0) <= 30))
  assert.ok(table.map((row) => row.map((part) => part.text).join("")).join(" ").replace(/\s+/g, " ").includes("table wrapping"))
  const presenter = createState()
  presenter.startTurn("run it")
  presenter.handle("question_asked", {
    request_id: "r1", kind: "approval", tool_name: "bash", choices: ["Yes", "No"],
    question: `Run command?\n${"echo very-long-argument ".repeat(12)}TAIL`,
  })
  const shown = screen(viewModel(presenter), 80, 40).join("\n")
  assert.ok(shown.includes("TAIL"))
})

test("reasoning streams as Thinking…, finishes as Thought, and folds into the run's summary", () => {
  const presenter = createState()
  presenter.startTurn("think")
  presenter.handle("turn_started", { turn: 1 })
  presenter.handle("reasoning_delta", { delta: "**Checking** the caller" })
  presenter.handle("reasoning_delta", { delta: " and the callee." })
  let shown = screen(viewModel(presenter), 80, 30).join("\n")
  assert.match(shown, /Thinking…/)
  assert.match(shown, /Checking the caller and the callee\./)
  presenter.handle("tool_call_started", { tool_call_id: "c1", tool_name: "read_file" })
  presenter.handle("tool_execution_started", { tool_call_id: "c1", tool_name: "read_file", arguments: { path: "a.py" } })
  presenter.handle("tool_execution_completed", { tool_call_id: "c1", tool_name: "read_file", result: "x", status: "done" })
  shown = screen(viewModel(presenter), 80, 30).join("\n")
  assert.match(shown, /Thought \d/)
  presenter.handle("text_delta", { delta: "Done." })
  presenter.handle("run_completed", { status: "completed" })
  shown = screen(viewModel(presenter), 80, 30).join("\n")
  assert.match(shown, /Checking the caller and the callee\./)
  assert.doesNotMatch(shown, /Thought \d.*\n.*\*\*/)
})

test("a pasted image path attaches; prompts show images and long pastes behind chips", async () => {
  const { mkdtempSync, writeFileSync } = await import("node:fs")
  const { join } = await import("node:path")
  const { tmpdir } = await import("node:os")
  const { attach, droppedImagePaths } = await import("../src/images.ts")
  const dir = mkdtempSync(join(tmpdir(), "img-"))
  const png = join(dir, "shot one.png")
  writeFileSync(png, Buffer.from("89504e470d0a1a0a", "hex"))
  assert.deepEqual(droppedImagePaths(`'${png}'`), [png])
  assert.deepEqual(droppedImagePaths(png.replace(" ", "\\ ")), [png])
  assert.deepEqual(droppedImagePaths(`look at ${png}`), [])
  const image = attach(png, "[Image 1]")
  assert.ok(typeof image !== "string" && image.dataUrl.startsWith("data:image/png;base64,iVBOR"))
  const presenter = createState()
  const long = "x".repeat(150)
  presenter.startTurn(`see [Image 1] and ${long}`, [{ number: "1", filename: "shot one.png", mediaType: "image/png", path: png, summary: "" }], [long])
  presenter.endTurn()
  let layout: ReturnType<typeof draw> | null = null
  const app = createTestApp({ columns: 80, rows: 20, view: (frame) => void (layout = draw(frame, viewModel(presenter))) })
  const shown = app.screen().join("\n")
  assert.match(shown, />  see \[Image 1\] and \[150 chars\]/)
  const kinds = layout!.hits.filter((hit) => hit.kind === "transcript").map((hit) => hit.click?.kind)
  assert.deepEqual(kinds, ["image", "paste"])
})

test("selected transcript text comes back as the reader sees it", async () => {
  const { selectionText } = await import("../src/view.ts")
  const presenter = createState()
  presenter.startTurn("first line of the question")
  presenter.handle("text_delta", { delta: "An answer\n\nwith two paragraphs." })
  presenter.handle("run_completed", {})
  const model = viewModel(presenter)
  let layout: ReturnType<typeof draw> | null = null
  createTestApp({ columns: 80, rows: 24, view: (frame) => void (layout = draw(frame, model)) })
  const lines = layout!.transcript.lines
  const plain = lines.map((line) => " ".repeat(line.x) + line.row.map((part) => part.text).join(""))
  const at = plain.findIndex((line) => line.includes("An answer"))
  const end = plain.findIndex((line) => line.includes("with two"))
  const text = selectionText(lines, { from: { line: at, column: plain[at].indexOf("An") }, to: { line: end, column: plain[end].indexOf("two") + 2 } })
  assert.equal(text, "An answer\n\nwith two")
})

test("a subagent gets its own transcript, its row follows its status, and its questions come here", () => {
  const presenter = createState()
  presenter.startTurn("delegate")
  presenter.handle("tool_call_started", { tool_call_id: "spawn1", tool_name: "spawn_agent" })
  presenter.handle("tool_execution_started", { tool_call_id: "spawn1", tool_name: "spawn_agent", arguments: { prompt: "count files", label: "counter" } })
  presenter.handle("agent_spawned", { child_id: "kid1", agent_id: "root", label: "counter", prompt: "count files", parent_call_id: "spawn1", model_id: "m" })
  presenter.handle("run_started", { agent_id: "kid1", parent_id: "root", model_id: "m" })
  presenter.handle("text_delta", { agent_id: "kid1", parent_id: "root", delta: "There are 3 files." })
  const sub = presenter.state.subagents.get("kid1")!
  assert.equal(sub.label, "counter")
  const childState = sub.view.state as typeof presenter.state
  assert.equal(childState.entries[0].kind, "user")
  let shown = screen(viewModel(presenter), 80, 24).join("\n")
  assert.match(shown, /Subagent counter/)
  presenter.handle("question_asked", { agent_id: "kid1", parent_id: "root", request_id: "q1", question: "Which folder?", choices: [] })
  assert.equal(presenter.state.question?.requestId, "q1")
  presenter.handle("agent_completed", { child_id: "kid1", agent_id: "root", output_text: "There are 3 files." })
  assert.equal(sub.status, "completed")
  assert.equal(presenter.state.question, null)
  shown = screen(viewModel(presenter), 80, 24).join("\n")
  assert.match(shown, /Subagent counter · Ctrl\+G|Subagent counter completed/)
  const child = screen({ ...viewModel(presenter), state: childState, child: { label: "counter", heading: ["counter · completed", "child kid1"], hint: "Esc back", composer: false } }, 80, 24).join("\n")
  assert.match(child, /count files/)
  assert.match(child, /There are 3 files\./)
  assert.match(child, /Esc back/)
})

test("a subagent's interface card draws on its own screen, not in the parent transcript", () => {
  const presenter = createState()
  presenter.startTurn("delegate")
  presenter.handle("agent_spawned", { child_id: "kid2", agent_id: "root", label: "tuner", prompt: "tune it", parent_call_id: "spawn2", model_id: "m" })
  presenter.handle("run_started", { agent_id: "kid2", parent_id: "root", model_id: "m" })
  const spec = { root: "s", elements: { s: { type: "Stat", props: { label: "Cost", value: "$114/mo" }, children: [] } } }
  presenter.handle("ui_shown", { agent_id: "kid2", parent_id: "root", id: "costs", title: "Costs", spec })
  const sub = presenter.state.subagents.get("kid2")!
  const childState = sub.view.state as typeof presenter.state
  assert.ok(childState.cards.has("costs"))
  assert.ok(!presenter.state.cards.has("costs"))
  const placements = (model: ViewModel) => {
    let cards = 0
    const app = createTestApp({ columns: 100, rows: 30, view: (frame) => void (cards = draw(frame, model).cards.length) })
    app.screen()
    return cards
  }
  assert.equal(placements(viewModel(presenter)), 0)
  const child = { ...viewModel(presenter), state: childState, welcome: null, child: { label: "tuner", heading: ["tuner · running", "child kid2"] as [string, string], hint: "Esc back", composer: true } }
  assert.equal(placements(child), 1)
})
