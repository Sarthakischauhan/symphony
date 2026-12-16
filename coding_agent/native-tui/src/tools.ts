// How a tool call reads on its transcript row: a port of coding_agent/tui/tools.py
// (labels, details, header targets) and of the headers the cards in
// tool_views.py draw (Bash with its exit code and time, Update with its diff
// stats, Read with its line range).

import { literal } from "./palette.ts"
import type { ToolCall } from "./state.ts"
import { lookup } from "./text.ts"
import type { Row } from "./text.ts"

const LABELS: Record<string, string[]> = {
  bash: ["Bash", "$"],
  generate_ui: ["Interface", "◆"],
  search: ["Search", "⌕"],
  web_search: ["Web Search", "⌕"],
  write_file: ["Write", "+"],
  generate_image: ["Image", "└"],
  patch: ["Update", "±"],
  read_file: ["Read", "└"],
  save_artifact: ["Save Artifact", "◆"],
  spawn_agent: ["Subagent", "↳"],
}

function titleCase(value: string) {
  return value.replace(/_/g, " ").replace(/\w\S*/g, (word) => word.slice(0, 1).toUpperCase() + word.slice(1).toLowerCase())
}

// The label and icon a tool's rows use.
function toolLabel(name: string) {
  return lookup(LABELS, name, [titleCase(name), "›"])
}

// json.dumps(value, ensure_ascii=False, separators=(", ", ": ")).
function pyJson(value: unknown): string {
  if (value === null || value === undefined) {
    return "null"
  }
  if (Array.isArray(value)) {
    return `[${value.map(pyJson).join(", ")}]`
  }
  if (typeof value === "object") {
    const entries = Object.keys(value as Record<string, unknown>).map(
      (key) => `${JSON.stringify(key)}: ${pyJson((value as Record<string, unknown>)[key])}`,
    )
    return `{${entries.join(", ")}}`
  }
  if (typeof value === "boolean") {
    return value ? "true" : "false"
  }
  if (typeof value === "number") {
    return Number.isInteger(value) ? String(value) : String(value)
  }
  return JSON.stringify(value)
}

function compactJson(args: Record<string, unknown>) {
  return Object.keys(args).length ? pyJson(args) : ""
}

function clip(value: string, limit = 420) {
  const text = value.trim()
  return text.length <= limit ? text : `${text.slice(0, limit).trimEnd()}…`
}

// The first complete `"key": "..."` string in a partial JSON blob.
function stringField(raw: string, key: string) {
  const match = new RegExp(`"${key.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}"\\s*:\\s*"((?:\\\\.|[^"\\\\])*)"`).exec(raw)
  if (match === null) {
    return null
  }
  try {
    return JSON.parse(`"${match[1]}"`) as string
  } catch {
    return null
  }
}

function patchPath(args: Record<string, unknown>, raw = "", result = "") {
  const path = String(args.path ?? "").trim()
  if (path) {
    return path
  }
  const fromRaw = stringField(raw, "path")
  if (fromRaw !== null) {
    return fromRaw
  }
  for (const pattern of [
    /^(?:patched|updated) (.+?)(?: \(|$)/im,
    /^noop: .* in (.+?); no change/im,
    /^old_str not found in (.+)$/im,
    /^error: (?:file not found|not a file|file is not valid UTF-8 text): (.+)$/im,
    /^error: failed to (?:read|write) (.+?): /im,
  ]) {
    const match = pattern.exec(result)
    if (match) {
      return match[1].trim()
    }
  }
  return ""
}

function toolDetail(name: string, args: Record<string, unknown>, raw = "") {
  if (name === "generate_ui") {
    return String(args.title ?? "") || stringField(raw, "title") || "…"
  }
  if (name === "bash") {
    return String(args.command ?? "") || raw
  }
  if (name === "search" || name === "web_search") {
    return String(args.query ?? args.pattern ?? "") || compactJson(args)
  }
  if (name === "patch") {
    return patchPath(args, raw)
  }
  if (["write_file", "generate_image", "read_file", "save_artifact"].includes(name)) {
    const path = String(args.path ?? "")
    return path || compactJson(args) || raw
  }
  return compactJson(args) || raw
}

function readFileDetail(args: Record<string, unknown>, raw: string) {
  let path = String(args.path ?? "")
  if (!path) {
    const found = stringField(raw, "path")
    if (found === null) {
      return raw
    }
    path = found
  }
  const offset = Number(args.offset ?? 1) || 1
  const limit = Number(args.limit ?? 0) || 0
  if (offset === 1 && !limit) {
    return path
  }
  return `${path}  lines ${offset}–${limit ? offset + limit - 1 : "…"}`
}

// The path, command or query beside the verb; a path shows its last part.
function headerTarget(summary: string) {
  const text = summary.split(/\s+/).join(" ").trim()
  if (!text) {
    return ""
  }
  const space = text.indexOf(" ")
  const head = space < 0 ? text : text.slice(0, space)
  const rest = space < 0 ? "" : text.slice(space + 1)
  if (head.includes("/") || head.startsWith("~") || head.startsWith(".")) {
    const leaf = head.replace(/\\/g, "/").replace(/\/+$/, "").split("/").pop()?.trim() ?? ""
    if (leaf) {
      return rest ? `${leaf} ${rest}`.trim() : leaf
    }
  }
  return text
}

// Lines added and removed between two texts, as difflib's grouped opcodes count them.
function lineDiffStats(oldText: string, newText: string) {
  const a = oldText ? oldText.split(/\r?\n/) : []
  const b = newText ? newText.split(/\r?\n/) : []
  if (oldText.endsWith("\n")) {
    a.pop()
  }
  if (newText.endsWith("\n")) {
    b.pop()
  }
  // Longest common subsequence of lines; the rest are additions and removals.
  const rows = a.length + 1
  const columns = b.length + 1
  if (rows * columns > 4_000_000) {
    return { added: b.length, removed: a.length }
  }
  const table = new Uint32Array(rows * columns)
  for (let i = a.length - 1; i >= 0; i--) {
    for (let j = b.length - 1; j >= 0; j--) {
      table[i * columns + j] = a[i] === b[j] ? table[(i + 1) * columns + j + 1] + 1 : Math.max(table[(i + 1) * columns + j], table[i * columns + j + 1])
    }
  }
  const common = table[0]
  return { added: b.length - common, removed: a.length - common }
}

// What a card's header shows after the label: its summary line.
function cardSummary(call: ToolCall) {
  if (call.detail) {
    return call.detail
  }
  if (call.name === "read_file") {
    return readFileDetail(call.args, call.raw)
  }
  if (call.name === "patch") {
    const path = patchPath(call.args, call.raw, call.result)
    const summary = call.summary
    if (summary && typeof summary.added === "number" && typeof summary.removed === "number") {
      return path ? `${path} +${summary.added} -${summary.removed}` : `+${summary.added} -${summary.removed}`
    }
    const oldText = String(call.args.old_str ?? "")
    const newText = String(call.args.new_str ?? "")
    if (!oldText && !newText) {
      return path
    }
    const stats = lineDiffStats(oldText, newText)
    if (!stats.added && !stats.removed) {
      return path
    }
    return path ? `${path} +${stats.added} -${stats.removed}` : `+${stats.added} -${stats.removed}`
  }
  return toolDetail(call.name, call.args, call.raw)
}

const STATUS_COLORS: Record<string, string> = {
  preparing: literal.toolLive,
  running: literal.toolLive,
  done: literal.toolDone,
  failed: literal.failed,
}

// tool_header_text: the status-colored label, a muted target and the facts.
function headerRow(label: string, target: string, status: string, facts = ""): Row {
  const color = lookup(STATUS_COLORS, status, literal.toolTarget)
  const row: Row = [{ text: label, style: { fg: color, bold: true } }]
  if (target) {
    row.push({ text: ` ${target}`, style: { fg: literal.toolTarget } })
  }
  if (facts) {
    row.push({ text: `  ${facts}`, style: { fg: color } })
  }
  return row
}

// The header of a live or kept card.
function toolHeader(call: ToolCall): Row {
  const live = call.status === "preparing" || call.status === "running"
  if (call.name === "bash") {
    const facts = [
      call.exitCode ? `exit ${call.exitCode}` : "",
      call.duration !== null && !live ? `${call.duration.toFixed(1)}s` : "",
    ].filter(Boolean)
    return headerRow("Bash", headerTarget(clip(cardSummary(call), 180)), call.status, facts.join(" · "))
  }
  const label = call.label || toolLabel(call.name)[0]
  return headerRow(label, headerTarget(clip(cardSummary(call), 140)), call.status)
}

export { cardSummary, clip, compactJson, headerTarget, lineDiffStats, pyJson, readFileDetail, stringField, toolDetail, toolHeader, toolLabel }
