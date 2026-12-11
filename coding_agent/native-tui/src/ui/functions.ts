// The $computed functions every card's props may call. prepareSpec (cards.ts) turns an agent's
// {"$calc": "${{replicas * 38}}/mo"} into {"$computed": "calc", ...}; the patched json-render
// renderer (scripts/patch-json-render.mjs) hands these to its prop resolution.

import { resolve, type Scope, type Value } from "./expr.ts"

// The card's top-level state as the expression language sees it: numbers, text, flags and lists.
function scopeOf(state: unknown): Scope {
  const scope: Scope = {}
  if (state === null || typeof state !== "object") return scope
  for (const [key, value] of Object.entries(state as Record<string, unknown>)) {
    if (typeof value === "number" || typeof value === "string" || typeof value === "boolean") scope[key] = value
    else if (Array.isArray(value)) scope[key] = Array.from(value).map(String)
  }
  return scope
}

const FUNCTIONS: Record<string, (args: Record<string, unknown>) => unknown> = {
  calc: (args) => {
    const value: Value | null = resolve(args.source, scopeOf(args.state))
    return value === null ? "—" : value
  },
}

export { FUNCTIONS, scopeOf }
