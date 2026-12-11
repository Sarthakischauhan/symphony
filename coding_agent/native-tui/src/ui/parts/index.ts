// Symphony's own parts, by the type name the agent uses. json-render's standard parts come with
// json-render; these are added beside them (render.ts). Add a part: write its renderer, add it here,
// add it to coding_agent/addons/ui/parts.py so the model may use it, and give it a size in
// cards.ts and scripts/patch-json-render.mjs.

import type { ComponentRegistry } from "@json-render/tui"

import { Badge, Callout, Divider, Stat, Steps } from "./display.ts"
import { Rating, Segmented, Slider, Toggle } from "./inputs.ts"

const PARTS: ComponentRegistry = { Slider, Rating, Segmented, Toggle, Stat, Badge, Steps, Divider, Callout }

export { PARTS }
