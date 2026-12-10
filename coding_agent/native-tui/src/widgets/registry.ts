// Every widget component by the type name agents use. Add a component: write its file, add a line.
import { input } from "./controls/input.ts"
import { multiselect } from "./controls/multiselect.ts"
import { rating } from "./controls/rating.ts"
import { segmented } from "./controls/segmented.ts"
import { select } from "./controls/select.ts"
import { slider } from "./controls/slider.ts"
import { toggle } from "./controls/toggle.ts"
import { badge } from "./display/badge.ts"
import { divider } from "./display/divider.ts"
import { meter } from "./display/meter.ts"
import { note } from "./display/note.ts"
import { sparkline } from "./display/sparkline.ts"
import { stat } from "./display/stat.ts"
import { steps } from "./display/steps.ts"
import type { ControlKind, DisplayKind } from "./kit.ts"

export const DISPLAYS: Record<string, DisplayKind> = { stat, meter, sparkline, badge, text: note, divider, steps }

export const CONTROLS: Record<string, ControlKind> = { text: input, textarea: input, number: input, checkbox: toggle, select, segmented, multiselect, slider, rating }

export function display(type: string): DisplayKind | null {
  return Object.hasOwn(DISPLAYS, type) ? DISPLAYS[type] : null
}

export function control(type: string): ControlKind | null {
  return Object.hasOwn(CONTROLS, type) ? CONTROLS[type] : null
}
