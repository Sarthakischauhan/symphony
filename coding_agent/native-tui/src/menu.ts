// The menu above the composer: slash commands, the /model, /personality and
// /effort pickers, `@` file matches, and questions that are not approvals.
// A port of SlashMenu in coding_agent/tui/composer.py and of the matching in
// coding_agent/commands/catalog.py.

import type { Catalog, Command, Option } from "./api.ts"
import { colors } from "./palette.ts"
import type { Question } from "./state.ts"
import { lookup } from "./text.ts"
import type { Row } from "./text.ts"

type MenuKind = "commands" | "models" | "personalities" | "efforts" | "files" | "question" | "form"

type Menu = {
  kind: MenuKind
  // Rows before the choices that cannot be chosen: a question, "FILES".
  headers: Row[]
  choices: Row[]
  // What choosing each row puts in the composer (or answers).
  values: string[]
  hint: Row
  selected: number
  // The first row in view when the menu scrolls.
  offset: number
}

type FileMatch = { path: string; description: string }

const ACTIVE_MENTION = /(?:^|\s)@([^\s@]*)$/

// The active `@query` at the end of the prompt: its start and its query.
function activeMention(value: string) {
  const match = ACTIVE_MENTION.exec(value)
  if (match === null) {
    return null
  }
  const start = match.index + (match[0].startsWith("@") ? 0 : 1)
  return { start, query: match[1] }
}

// Replace the active mention with the chosen path and a space.
function completeMention(value: string, path: string) {
  const active = activeMention(value)
  return active === null ? `${value}@${path} ` : `${value.slice(0, active.start)}@${path} `
}

function described(label: string, description: string): Row {
  return [
    { text: `   ${label}`, style: { fg: "#c5c5c5", bold: true } },
    { text: description, style: { fg: "#858585" } },
  ]
}

function commandMatches(value: string, catalog: Catalog) {
  if (!value.startsWith("/") || value.includes(" ")) {
    return []
  }
  const prefix = value.slice(1).toLowerCase()
  return catalog.commands.filter(
    (command) => command.name.startsWith(prefix) && (catalog.supports_effort || command.name !== "effort"),
  )
}

function modelMatches(value: string, models: Option[]) {
  const needle = value.trim().toLowerCase()
  return models.filter((model) => !needle || model.id.toLowerCase().includes(needle) || model.label.toLowerCase().includes(needle))
}

function optionMatches(value: string, options: Option[]) {
  const needle = value.trim().toLowerCase()
  return options.filter(
    (item) =>
      !needle ||
      item.id.toLowerCase().includes(needle) ||
      item.label.toLowerCase().includes(needle) ||
      item.id.replace(/_/g, " ").toLowerCase().includes(needle),
  )
}

function modelRow(model: Option, current: string): Row {
  const active = model.id === current
  const name = model.label || model.id.split(":").slice(1).join(":")
  const provider = model.id.split(":")[0]
  const row: Row = [
    { text: active ? "  ▸ " : "    ", style: { fg: colors.accent, bold: true } },
    { text: name, style: active ? { fg: "#ededed", bold: true } : { fg: "#d0d0d0" } },
    { text: `   ${provider}`, style: { fg: "#737373" } },
  ]
  if (model.description && model.description !== provider) {
    const parts = model.description.split("·")
    row.push({ text: `  ${parts.slice(1).join("·").trim() || parts[0].trim()}`, style: { fg: "#5f5f5f" } })
  }
  return row
}

function fileRow(file: FileMatch): Row {
  const slash = file.path.lastIndexOf("/")
  const parent = slash < 0 ? "" : file.path.slice(0, slash + 1)
  const name = slash < 0 ? file.path : file.path.slice(slash + 1)
  const occupied = 5 + parent.length + name.length
  return [
    { text: "  @  ", style: { fg: "#7085ba" } },
    { text: parent, style: { fg: "#737373" } },
    { text: name, style: { fg: "#d0d0d0" } },
    { text: " ".repeat(Math.max(3, 58 - occupied)), style: {} },
    { text: file.description, style: { fg: "#5f5f5f" } },
  ]
}

const HINT: Row = [{ text: "   ↑/↓ select  ·  Enter choose  ·  Tab complete", style: { fg: "#505050" } }]

function menu(kind: MenuKind, choices: Row[], values: string[], hint: Row = HINT, headers: Row[] = [], selected = 0): Menu | null {
  if (!choices.length && kind !== "question") {
    return null
  }
  return { kind, headers, choices, values, hint, selected: Math.min(selected, Math.max(0, choices.length - 1)), offset: 0 }
}

// The menu the prompt's text calls for, or null for none.
function menuFor(value: string, catalog: Catalog | null, files: FileMatch[] | null): Menu | null {
  if (value && !value.startsWith("/") && !value.includes("@")) {
    return null
  }
  const mention = activeMention(value)
  if (mention !== null) {
    if (files === null || !files.length) {
      return null
    }
    return menu(
      "files",
      files.map(fileRow),
      files.map((file) => `@${file.path}`),
      [{ text: "  ↑↓ select   Tab insert   Enter choose", style: { fg: "#505050" } }],
      [[{ text: "  FILES", style: { fg: "#666666" } }]],
    )
  }
  if (catalog === null) {
    return null
  }
  const current = catalog.current
  if (value.startsWith("/model ")) {
    const models = modelMatches(value.slice("/model ".length), catalog.models)
    return menu("models", models.map((model) => modelRow(model, current.model)), models.map((model) => `/model ${model.id}`))
  }
  if (value.startsWith("/personality ")) {
    const items = optionMatches(value.slice("/personality ".length), catalog.personalities)
    return menu(
      "personalities",
      items.map((item) => described(`${item.id === current.personality ? "●" : "○"} ${item.id.padEnd(27)}`, item.description)),
      items.map((item) => `/personality ${item.id}`),
    )
  }
  if (value.startsWith("/effort ")) {
    const items = optionMatches(value.slice("/effort ".length), catalog.efforts)
    const selected = Math.max(0, items.findIndex((item) => item.id === current.effort))
    return menu(
      "efforts",
      items.map((item) => described(`${item.id === current.effort ? "●" : "○"} ${item.label.padEnd(27)}`, item.description)),
      items.map((item) => `/effort ${item.id}`),
      HINT,
      [],
      selected,
    )
  }
  const commands: Command[] = commandMatches(value, catalog)
  return menu(
    "commands",
    commands.map((command) => described(command.usage.padEnd(22), command.description)),
    commands.map((command) => `/${command.name}`),
  )
}

// A question that is not an approval, as the slash menu shows it.
function questionMenu(question: Question, checked: Set<string>): Menu {
  const choices = question.choices.map((choice, index): Row => {
    const mark = question.multi ? (checked.has(choice) ? "[x] " : "[ ] ") : ""
    const row: Row = [{ text: `   ${index + 1}. ${mark}${choice}`, style: { fg: "#c5c5c5" } }]
    const description = lookup(question.descriptions, choice, "")
    if (description) {
      row.push({ text: `  — ${description}`, style: { fg: "#858585" } })
    }
    return row
  })
  const hint = question.multi
    ? "   ↑/↓ move  ·  Space toggle  ·  Enter submit  ·  type a custom answer"
    : question.choices.length
      ? "   ↑/↓ select  ·  Enter choose  ·  type a custom answer"
      : "   Type an answer  ·  Enter submit"
  return {
    kind: "question",
    headers: [[{ text: `?  ${question.question}`, style: { fg: "#d7d7d7", bold: true } }]],
    choices,
    values: question.choices,
    hint: [{ text: hint, style: { fg: "#505050" } }],
    selected: question.selected,
    offset: 0,
  }
}

function moveSelection(current: Menu, step: number) {
  if (current.choices.length) {
    current.selected = (current.selected + step + current.choices.length) % current.choices.length
  }
}

export { activeMention, completeMention, menuFor, moveSelection, questionMenu }
export type { FileMatch, Menu }
