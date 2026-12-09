import assert from "node:assert/strict"
import { test } from "node:test"
import { createForm, formMenu, formMoveOption, formSubmission, formToggle } from "../src/form.ts"
import { createState } from "../src/state.ts"

test("question event creates declarative form and produces typed JSON", () => {
  const presenter = createState()
  presenter.handle("question_asked", { request_id: "1", kind: "generative_ui", question: "Settings", ui: { title: "Settings", fields: [
    { id: "name", label: "Name", type: "text" }, { id: "notes", label: "Notes", type: "textarea", required: false },
    { id: "count", label: "Count", type: "number", default: 2 }, { id: "enabled", label: "Enabled", type: "checkbox" },
    { id: "choice", label: "Choice", type: "select", options: [{label:"One",value:"1"},{label:"Two",value:"2"}] },
    { id: "tags", label: "Tags", type: "multiselect", options: [{label:"A",value:"a"},{label:"B",value:"b"}] },
    { id: "traffic", label: "Traffic", type: "slider", min: 0, max: 1, step: 0.3, default: 0.6 },
  ] } })
  const form = presenter.state.question!.form!
  assert.equal(formSubmission(form), null)
  form.values.name = "Ada"
  form.selected = 3; formToggle(form)
  form.selected = 4; formMoveOption(form, 1)
  form.selected = 5; form.option = 0; formMoveOption(form, 1); formToggle(form)
  form.selected = 6; formMoveOption(form, 1); formMoveOption(form, 1)
  assert.match(formMenu(form).choices[6][0].text, /━.*●.*0\.9/)
  assert.deepEqual(JSON.parse(formSubmission(form)!), { name: "Ada", count: 2, enabled: true, choice: "2", tags: ["b"], traffic: 0.9 })
})

test("malformed forms fall back to ordinary question input", () => {
  assert.equal(createForm({fields: [{ id: "x", type: "unknown", label: "X" }]}), null)
  const presenter = createState()
  presenter.handle("question_asked", { request_id: "1", kind: "generative_ui", question: "Bad", ui: {} })
  assert.equal(presenter.state.question!.form, null)
})
