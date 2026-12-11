// Draws the generate_ui cards with json-render (@json-render/tui): each card is a json-render
// session rendered into its own rows of the transcript, in the app's theme, with Symphony's own
// parts (parts/) beside json-render's. Loaded on demand (main.ts), so a build that cannot run
// json-render still starts.

import { createSession, renderSession, type Spec as JsonSpec, type TuiSession } from "@json-render/tui"
import { type Frame, type Rect } from "tui"

import { colors } from "../palette.ts"
import { liveState, type Placement, prefixOf, prepareSpec, type UiCard } from "./cards.ts"
import { PARTS } from "./parts/index.ts"

// What a card tells the client: it changed, it exited (a waiting card's answer), or one of its
// send actions ran (a message for the agent).
type Hooks = {
  changed: () => void
  exited: (card: UiCard, outcome: unknown) => void
  sent: (card: UiCard, name: string, state: unknown) => void
}

type Live = { session: TuiSession; version: number; unsubscribe: () => void }

const live = new Map<string, Live>()

// The card's session, made again when the agent redraws the card: the user's values carry over
// unless it reset.
function liveFor(card: UiCard, hooks: Hooks): Live {
  let found = live.get(card.id)
  if (found !== undefined && found.version === card.version) {
    return found
  }
  const before = found !== undefined && !card.reset ? found.session.state : null
  found?.unsubscribe()
  const spec = prepareSpec(card.spec, prefixOf(card))
  const state = before !== null && typeof before === "object" ? { ...(spec.state ?? {}), ...(before as Record<string, unknown>) } : spec.state ?? {}
  // The state goes in on its own: json-render would seed the store from a spec's own state instead.
  const session = createSession({
    spec: { root: spec.root, elements: spec.elements } as unknown as JsonSpec,
    state,
    actions: {
      send: (params, context) => {
        hooks.sent(card, typeof params.name === "string" && params.name ? params.name : "send", context.state)
      },
    },
  })
  const version = card.version
  liveState.set(card.id, { spec, state: session.state, version })
  const unsubscribe = session.subscribe(() => {
    liveState.set(card.id, { spec, state: session.state, version })
    if (session.status.phase === "closed" && card.status !== "done") {
      card.status = "done"
      hooks.exited(card, session.outcome)
    }
    hooks.changed()
  })
  found = { session, version, unsubscribe }
  live.set(card.id, found)
  return found
}

// Draw each card that shows in the transcript. A card cut by the transcript's edges is drawn whole
// and the rows outside the transcript are put back as they were.
function drawCards(frame: Frame, placements: Placement[], hooks: Hooks) {
  for (const { card, rect, clip } of placements) {
    const state = liveFor(card, hooks)
    const cells = frame.cells
    const saved: { row: number; chars: Uint32Array; styles: Uint32Array; widths: Uint8Array }[] = []
    for (let row = rect.y; row < rect.y + rect.rows; row++) {
      if (row >= 0 && row < cells.rows && (row < clip.top || row >= clip.bottom)) {
        const from = row * cells.columns
        const to = from + cells.columns
        saved.push({ row, chars: cells.chars.slice(from, to), styles: cells.styles.slice(from, to), widths: cells.widths.slice(from, to) })
      }
    }
    const whole = frame.rect
    const focusables = frame.focusables.slice()
    const before = { regions: frame.regions.length, traps: frame.traps.length }
    frame.rect = rect
    try {
      renderSession(frame, state.session, PARTS)
    } finally {
      frame.rect = whole
    }
    // json-render treats an open dialog as modal for the whole frame: it drops every other focusable
    // and traps the keys. In the chat a card is modal only within itself, so the composer and other
    // cards keep their focus, and the trap holds only while the card has the keys.
    const added = frame.focusables.filter((item) => !focusables.includes(item))
    const done = card.status === "done"
    frame.focusables = done ? focusables : [...focusables, ...added]
    const inside = added.some((item) => item.id === frame.focused)
    if (done || !inside) {
      frame.traps.splice(before.traps)
    }
    if (done) {
      // A finished card stays on screen as it ended, but takes no keys or clicks.
      frame.regions.splice(before.regions)
      if (inside) {
        frame.focused = "prompt"
      }
    }
    themeDefaults(frame, rect)
    for (const kept of saved) {
      const from = kept.row * cells.columns
      cells.chars.set(kept.chars, from)
      cells.styles.set(kept.styles, from)
      cells.widths.set(kept.widths, from)
    }
  }
}

// Cells a component left in the terminal's own colors take the theme's text and background.
function themeDefaults(frame: Frame, rect: Rect) {
  const cells = frame.cells
  const styles = frame.styles
  const RGB = 16777216
  const fg = Number.parseInt(colors.foreground.slice(1), 16) | RGB
  const bg = Number.parseInt(colors.background.slice(1), 16) | RGB
  const cache = new Map<number, number>()
  for (let y = Math.max(0, rect.y); y < Math.min(cells.rows, rect.y + rect.rows); y++) {
    for (let x = Math.max(0, rect.x); x < Math.min(cells.columns, rect.x + rect.columns); x++) {
      const index = y * cells.columns + x
      const id = cells.styles[index]
      if (id & 0x80000000) {
        continue
      }
      let next = cache.get(id)
      if (next === undefined) {
        const foreground = styles.foregrounds[id] ?? -1
        const background = styles.backgrounds[id] ?? -1
        if (foreground !== -1 && background !== -1) {
          next = id
        } else {
          const attrs = styles.attributes[id] ?? 0
          const hex = (value: number) => `#${(value & 0xffffff).toString(16).padStart(6, "0")}` as `#${string}`
          next = styles.style({
            fg: foreground === -1 ? hex(fg) : foreground & RGB ? hex(foreground) : (foreground as 0),
            bg: background === -1 ? hex(bg) : background & RGB ? hex(background) : (background as 0),
            bold: (attrs & 1) !== 0,
            dim: (attrs & 2) !== 0,
            italic: (attrs & 4) !== 0,
            underline: (attrs & 8) !== 0,
            inverse: (attrs & 16) !== 0,
            strikethrough: (attrs & 32) !== 0,
            link: styles.links[id] || undefined,
          })
        }
        cache.set(id, next)
      }
      cells.styles[index] = next
    }
  }
}

// The first part of a card a key can reach, to move into it from the composer.
function firstFocus(frame: Frame, card: UiCard) {
  const prefix = prefixOf(card)
  return frame.focusables.find((item) => item.id.includes(prefix))?.id ?? null
}

export { drawCards, firstFocus }
export type { Hooks }
