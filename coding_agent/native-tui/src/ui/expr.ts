// A small expression language for {"$calc": "...{{expr}}..."} props in generated interfaces, over the
// card's top-level state. Agent text is parsed here and only ever evaluated by this interpreter: no
// eval, no property access, a fixed set of helpers.

export type Value = number | string | boolean | string[]
export type Scope = Record<string, Value>

type Token = { kind: "num" | "str" | "id" | "op"; text: string; value?: number | string }

const OPERATORS = ["&&", "||", "==", "!=", "<=", ">=", "+", "-", "*", "/", "%", "<", ">", "!", "?", ":", "(", ")", ","]
const MAX_SOURCE = 500
const MAX_TOKENS = 200
const MAX_DEPTH = 32

function tokenize(source: string): Token[] {
  if (source.length > MAX_SOURCE) throw new Error("too long")
  const tokens: Token[] = []
  let i = 0
  while (i < source.length) {
    const ch = source[i]
    if (ch === " " || ch === "\t" || ch === "\n") { i++; continue }
    const number = /^(\d+\.?\d*|\.\d+)(e[+-]?\d+)?/i.exec(source.slice(i))
    if (number) { tokens.push({ kind: "num", text: number[0], value: Number(number[0]) }); i += number[0].length }
    else if (ch === "'" || ch === '"') {
      const end = source.indexOf(ch, i + 1)
      if (end < 0) throw new Error("unterminated string")
      tokens.push({ kind: "str", text: ch, value: source.slice(i + 1, end) })
      i = end + 1
    } else {
      const id = /^[A-Za-z_][A-Za-z0-9_]*/.exec(source.slice(i))
      if (id) { tokens.push({ kind: "id", text: id[0] }); i += id[0].length }
      else {
        const op = OPERATORS.find((candidate) => source.startsWith(candidate, i))
        if (!op) throw new Error(`unexpected ${ch}`)
        tokens.push({ kind: "op", text: op })
        i += op.length
      }
    }
    if (tokens.length > MAX_TOKENS) throw new Error("too long")
  }
  return tokens
}

function num(value: Value) {
  if (typeof value === "number") return value
  if (typeof value === "boolean") return value ? 1 : 0
  if (Array.isArray(value)) return value.length
  const parsed = Number(value)
  return Number.isFinite(parsed) ? parsed : 0
}

function truthy(value: Value) {
  return Array.isArray(value) ? value.length > 0 : Boolean(value)
}

function show(value: Value): string {
  if (Array.isArray(value)) return value.join(", ")
  if (typeof value === "number") {
    if (!Number.isFinite(value)) return "—"
    return Number.isInteger(value) ? String(value) : String(Number(value.toFixed(2)))
  }
  return String(value)
}

const HELPERS: Record<string, (args: Value[]) => Value> = {
  min: (a) => Math.min(...a.map(num)),
  max: (a) => Math.max(...a.map(num)),
  clamp: (a) => Math.max(num(a[1]), Math.min(num(a[2]), num(a[0]))),
  round: (a) => Math.round(num(a[0])),
  floor: (a) => Math.floor(num(a[0])),
  ceil: (a) => Math.ceil(num(a[0])),
  abs: (a) => Math.abs(num(a[0])),
  fixed: (a) => num(a[0]).toFixed(Math.max(0, Math.min(6, Math.trunc(num(a[1] ?? 0))))),
  upper: (a) => show(a[0] ?? "").toUpperCase(),
  lower: (a) => show(a[0] ?? "").toLowerCase(),
  len: (a) => (Array.isArray(a[0]) ? a[0].length : show(a[0] ?? "").length),
}

function parse(tokens: Token[], scope: Scope): Value {
  let at = 0
  let depth = 0
  const peek = () => tokens[at]
  const eat = (text: string) => {
    if (peek()?.kind === "op" && peek().text === text) { at++; return true }
    return false
  }
  const expect = (text: string) => { if (!eat(text)) throw new Error(`expected ${text}`) }
  const nested = (inner: () => Value) => {
    if (++depth > MAX_DEPTH) throw new Error("too deep")
    const value = inner()
    depth--
    return value
  }

  const ternary = (): Value => nested(() => {
    const test = or()
    if (!eat("?")) return test
    const yes = ternary()
    expect(":")
    const no = ternary()
    return truthy(test) ? yes : no
  })
  const or = (): Value => {
    let left = and()
    while (eat("||")) { const right = and(); left = truthy(left) ? left : right }
    return left
  }
  const and = (): Value => {
    let left = equality()
    while (eat("&&")) { const right = equality(); left = truthy(left) ? right : left }
    return left
  }
  const equality = (): Value => {
    let left = comparison()
    for (;;) {
      if (eat("==")) { const right = comparison(); left = show(left) === show(right) }
      else if (eat("!=")) { const right = comparison(); left = show(left) !== show(right) }
      else return left
    }
  }
  const comparison = (): Value => {
    let left = additive()
    for (;;) {
      const op = ["<=", ">=", "<", ">"].find((candidate) => eat(candidate))
      if (!op) return left
      const a = num(left)
      const b = num(additive())
      left = op === "<" ? a < b : op === ">" ? a > b : op === "<=" ? a <= b : a >= b
    }
  }
  const additive = (): Value => {
    let left = multiplicative()
    for (;;) {
      if (eat("+")) {
        const right = multiplicative()
        left = typeof left === "string" || typeof right === "string" ? show(left) + show(right) : num(left) + num(right)
      } else if (eat("-")) left = num(left) - num(multiplicative())
      else return left
    }
  }
  const multiplicative = (): Value => {
    let left = unary()
    for (;;) {
      if (eat("*")) left = num(left) * num(unary())
      else if (eat("/")) left = num(left) / num(unary())
      else if (eat("%")) left = num(left) % num(unary())
      else return left
    }
  }
  const unary = (): Value => nested(() => {
    if (eat("-")) return -num(unary())
    if (eat("+")) return num(unary())
    if (eat("!")) return !truthy(unary())
    return primary()
  })
  const primary = (): Value => {
    const token = peek()
    if (!token) throw new Error("unexpected end")
    at++
    if (token.kind === "num" || token.kind === "str") return token.value as Value
    if (token.kind === "op" && token.text === "(") { const value = ternary(); expect(")"); return value }
    if (token.kind === "id") {
      if (token.text === "true") return true
      if (token.text === "false") return false
      if (eat("(")) {
        const helper = Object.hasOwn(HELPERS, token.text) ? HELPERS[token.text] : undefined
        if (!helper) throw new Error(`unknown function ${token.text}`)
        const args: Value[] = []
        if (!eat(")")) {
          do { args.push(ternary()) } while (eat(","))
          expect(")")
        }
        return helper(args)
      }
      if (!Object.hasOwn(scope, token.text)) throw new Error(`unknown name ${token.text}`)
      return scope[token.text]
    }
    throw new Error(`unexpected ${token.text}`)
  }

  const value = ternary()
  if (at !== tokens.length) throw new Error(`unexpected ${tokens[at].text}`)
  return value
}

export function evaluate(source: string, scope: Scope): Value | null {
  try {
    return parse(tokenize(source), scope)
  } catch {
    return null
  }
}

const TEMPLATE = /\{\{([^{}]*)\}\}/g

// A template's value: a lone {{expr}} keeps its type, mixed text becomes a string.
export function resolve(template: unknown, scope: Scope): Value | null {
  if (typeof template === "number" || typeof template === "boolean") return template
  if (typeof template !== "string") return null
  const whole = /^\{\{([^{}]*)\}\}$/.exec(template.trim())
  if (whole) return evaluate(whole[1], scope)
  return template.replace(TEMPLATE, (_, source: string) => {
    const value = evaluate(source, scope)
    return value === null ? "—" : show(value)
  })
}

export function text(template: unknown, scope: Scope): string {
  const value = resolve(template, scope)
  return value === null ? "—" : show(value)
}
