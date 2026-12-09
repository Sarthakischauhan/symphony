// Declarative form data only: never evaluate content received from an agent.
import type { Menu } from "./menu.ts"

type Option = { label: string; value: string }
type Field = { id: string; label: string; type: string; required: boolean; options: Option[]; placeholder: string; min: number; max: number; step: number; default: unknown }
export type Form = { title: string; description: string; fields: Field[]; values: Record<string, string | boolean | string[]>; selected: number; option: number; error: string }

export function createForm(input: unknown): Form | null {
  if (!input || typeof input !== "object") return null
  const spec = input as Record<string, unknown>
  if (!Array.isArray(spec.fields) || !spec.fields.length || spec.fields.length > 20) return null
  const fields: Field[] = []
  for (const raw of spec.fields) {
    if (!raw || typeof raw !== "object") return null
    const f = raw as Record<string, unknown>
    if (typeof f.id !== "string" || typeof f.label !== "string" || typeof f.type !== "string" || !["text", "textarea", "number", "slider", "checkbox", "select", "multiselect"].includes(f.type)) return null
    const options = Array.isArray(f.options) ? f.options.filter((o): o is Option => !!o && typeof o.label === "string" && typeof o.value === "string") : []
    if ((f.type === "select" || f.type === "multiselect") && !options.length) return null
    fields.push({ id: f.id, label: f.label, type: f.type, required: f.required !== false, options, placeholder: String(f.placeholder ?? ""), min: typeof f.min === "number" ? f.min : 0, max: typeof f.max === "number" ? f.max : 100, step: typeof f.step === "number" && f.step > 0 ? f.step : 1, default: f.default })
  }
  const values: Form["values"] = Object.create(null)
  for (const f of fields) {
    if (f.type === "checkbox") values[f.id] = f.default === true
    else if (f.type === "multiselect") values[f.id] = Array.isArray(f.default) ? f.default.filter((v): v is string => typeof v === "string" && f.options.some(o => o.value === v)) : []
    else if (f.type === "select") values[f.id] = f.options.some(o => o.value === f.default) ? String(f.default) : f.options[0].value
    else if (f.type === "slider") values[f.id] = String(typeof f.default === "number" ? Math.max(f.min, Math.min(f.max, f.default)) : f.min)
    else values[f.id] = typeof f.default === "string" || typeof f.default === "number" ? String(f.default) : ""
  }
  return { title: String(spec.title ?? "Form"), description: String(spec.description ?? ""), fields, values, selected: 0, option: 0, error: "" }
}

export function formMenu(form: Form): Menu {
  const fields = form.fields.map((field, i) => {
    const value = form.values[field.id]
    let shown = Array.isArray(value) ? field.options.filter(o => value.includes(o.value)).map(o => o.label).join(", ") : String(value)
    if (field.type === "slider") {
      const ratio = field.max > field.min ? (Number(value) - field.min) / (field.max - field.min) : 0
      const filled = Math.round(Math.max(0, Math.min(1, ratio)) * 12)
      shown = `${"━".repeat(filled)}●${"─".repeat(12 - filled)}  ${value}  (${field.min}–${field.max})`
    }
    if (field.type === "checkbox") shown = value ? "[x] On" : "[ ] Off"
    if (field.type === "select") shown = `‹ ${field.options.find(o => o.value === value)?.label ?? ""} ›`
    if (field.type === "multiselect" && i === form.selected) shown += `  [option: ${field.options[form.option]?.label ?? ""}]`
    return [{ text: `   ${field.label}${field.required ? " *" : ""}: ${shown || field.placeholder || "—"}`, style: { fg: "#c5c5c5" } }]
  })
  return { kind: "form", headers: [[{ text: form.title, style: { fg: "#d7d7d7", bold: true } }], ...(form.description ? [[{ text: form.description, style: { fg: "#858585" } }]] : []), ...(form.error ? [[{ text: form.error, style: { fg: "#ff7777" } }]] : [])], choices: fields, values: form.fields.map(f => f.id), hint: [{ text: "   ↑↓ field · ←→ option · Space toggle · Ctrl+Enter submit", style: { fg: "#858585" } }], selected: form.selected, offset: 0 }
}

export function formMoveOption(form: Form, step: number) {
  const f = form.fields[form.selected]
  if (f.type === "slider") {
    const maxIndex = Math.floor((f.max - f.min) / f.step + 1e-10)
    const index = Math.max(0, Math.min(maxIndex, Math.round((Number(form.values[f.id]) - f.min) / f.step) + step))
    form.values[f.id] = String(Number((f.min + index * f.step).toPrecision(15)))
    return
  }
  if (!f.options.length) return
  form.option = (form.option + step + f.options.length) % f.options.length
  if (f.type === "select") form.values[f.id] = f.options[form.option].value
}
export function formToggle(form: Form) {
  const f = form.fields[form.selected]
  if (f.type === "checkbox") form.values[f.id] = !form.values[f.id]
  if (f.type === "multiselect") {
    const value = f.options[form.option]?.value
    const selected = form.values[f.id] as string[]
    if (value) form.values[f.id] = selected.includes(value) ? selected.filter(v => v !== value) : [...selected, value]
  }
}
export function formSubmission(form: Form): string | null {
  const values: Record<string, unknown> = Object.create(null)
  for (const f of form.fields) {
    const value = form.values[f.id]
    if (typeof value === "string" && !value.trim() && f.type !== "select") {
      if (f.required) { form.error = `${f.label} is required`; return null }
      continue
    }
    if (Array.isArray(value) && !value.length && f.required) { form.error = `${f.label} is required`; return null }
    if (f.type === "number" || f.type === "slider") {
      const number = Number(value)
      if (!Number.isFinite(number)) { form.error = `${f.label} must be a number`; return null }
      values[f.id] = number
    } else values[f.id] = value
  }
  form.error = ""
  return JSON.stringify(values)
}
