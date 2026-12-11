// The one focusable primitive behind Symphony's input parts: it takes the keys and clicks a part
// handles, and keeps the part's value in json-render's state when the value is bound
// ({"$bindState": "/path"}), or here by element when it is not.

import type { ComponentRenderContext } from "@json-render/tui"
import { definePrimitive, type Frame, type Key, type PartFunction, type Rect, type RootFunction, type RootProps } from "tui"

type ControlProps = RootProps & {
  onKey: (key: Key) => boolean
  onClick: (x: number, y: number) => boolean
  paint: (frame: Frame, rect: Rect, focused: boolean) => void
}
type Empty = Record<string, never>
type ControlParts = { Root: RootFunction<Empty, Empty, ControlProps>; Face: PartFunction<Empty, Empty, ControlProps> }

const primitive = definePrimitive<Empty, Empty, ControlProps, ControlParts>({
  name: "symphony-control",
  state: () => ({}),
  api: () => ({}),
  slots: (slot, Root) => {
    const Face = slot("face", {
      focusable: true,
      keys: (key: Key, part) => part.props.onKey(key),
      mouse: (key: Key, part) => {
        const mouse = key.mouse
        if (mouse === undefined || mouse.action !== "press" || mouse.button !== "left") return false
        return part.props.onClick(mouse.x - part.rect.x, mouse.y - part.rect.y)
      },
      draw: (part) => part.props.paint(part.frame, part.rect, part.focused),
    })
    return { Root, Face }
  },
})

// Values of controls nobody bound, by element id (ids are unique to their card).
const local = new Map<string, unknown>()

type Control<T> = {
  coerce: (value: unknown) => T
  // The next value for a key or a click at (x, y) in the part, or null when it does not apply.
  key: (value: T, key: Key) => T | null
  click: (value: T, x: number, y: number, columns: number) => T | null
  paint: (frame: Frame, rect: Rect, value: T, focused: boolean) => void
}

function drawControl<T>(ctx: ComponentRenderContext, control: Control<T>) {
  const node = ctx.node
  const bound = node.bindings !== undefined && node.bindings.value !== undefined
  const read = () => control.coerce(bound ? ctx.readBinding("value") : local.has(node.id) ? local.get(node.id) : node.props.value)
  const write = (next: T | null) => {
    if (next === null) return false
    if (bound) ctx.writeBinding("value", next)
    else local.set(node.id, next)
    ctx.emit("change")
    ctx.frame.animate()
    return true
  }
  const label = typeof node.props.label === "string" ? node.props.label : undefined
  primitive.Root(ctx.frame, { id: node.id, label, onKey: (key) => write(control.key(read(), key)),
    onClick: (x, y) => write(control.click(read(), x, y, ctx.rect.columns)),
    paint: (frame, rect, focused) => control.paint(frame, rect, read(), focused) },
  (root) => primitive.Face(root, ctx.rect))
}

const isKey = (key: Key, name: string) => key.name === name && !key.ctrl && !key.alt
const isSpace = (key: Key) => key.name === "char" && key.text === " " && !key.ctrl && !key.alt
const step = (key: Key) => (isKey(key, "left") ? -1 : isKey(key, "right") ? 1 : 0)

export { drawControl, isKey, isSpace, step }
export type { Control }
