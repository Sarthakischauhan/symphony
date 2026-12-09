// A small syntax highlighter over the palette, coloring tokens the way the
// Textual interface's Pygments theme does (coding_agent/tui/syntax.py):
// keywords, builtins, strings, numbers, comments, operators, punctuation,
// and function and class names after `def`, `class` and `function`.

import { colors } from "./palette.ts"
import type { Row, Style } from "./text.ts"

const T: Record<string, Style> = {
  text: { fg: colors.foreground },
  space: { fg: colors.punctuation },
  comment: { fg: colors.comment, italic: true },
  keyword: { fg: colors.keyword },
  operator: { fg: colors.operator },
  punctuation: { fg: colors.punctuation },
  name: { fg: colors.variable },
  builtin: { fg: colors.constant },
  klass: { fg: colors.type, bold: true },
  decorator: { fg: colors.attribute },
  func: { fg: colors.function },
  string: { fg: colors.string },
  number: { fg: colors.number },
  tag: { fg: colors.tag },
}

const PY_KEYWORDS = new Set(
  "False None True as assert async await break class continue def del elif else except finally for from global if import lambda nonlocal pass raise return try while with yield match case".split(
    " ",
  ),
)
const PY_WORD_OPERATORS = new Set(["and", "or", "not", "in", "is"])
const PY_BUILTINS = new Set(
  "abs all any ascii bin bool breakpoint bytearray bytes callable chr classmethod compile complex delattr dict dir divmod enumerate eval exec filter float format frozenset getattr globals hasattr hash help hex id input int isinstance issubclass iter len list locals map max memoryview min next object oct open ord pow print property range repr reversed round set setattr slice sorted staticmethod str sum super tuple type vars zip self cls Exception ValueError TypeError KeyError IndexError RuntimeError".split(
    " ",
  ),
)
const JS_KEYWORDS = new Set(
  "await break case catch class const continue debugger default delete do else enum export extends finally for function if import in instanceof let new of return static super switch throw try typeof var void while with yield async from as interface type implements declare readonly public private protected".split(
    " ",
  ),
)
const JS_CONSTANTS = new Set(["true", "false", "null", "undefined", "NaN", "Infinity"])
const JS_BUILTINS = new Set(["this", "window", "document", "console", "Math", "JSON", "Object", "Array", "Promise", "String", "Number", "Boolean", "Map", "Set", "Error", "process", "require", "module"])
const SH_KEYWORDS = new Set("if then else elif fi for while until do done case esac in function select return".split(" "))
const SH_BUILTINS = new Set(
  "echo cd export source alias unset set read printf test exit eval exec shift trap local declare pwd cat ls grep sed awk git npm npx node python uv make rm cp mv mkdir touch curl".split(" "),
)

type Lang = "python" | "js" | "json" | "shell" | "text"

function langOf(name: string): Lang {
  const lexer = name.trim().toLowerCase()
  if (["python", "py", "python3", "py3", "pycon", "ipython"].includes(lexer)) {
    return "python"
  }
  if (["js", "javascript", "ts", "typescript", "tsx", "jsx", "mjs", "cjs"].includes(lexer)) {
    return "js"
  }
  if (["json", "jsonc", "json5"].includes(lexer)) {
    return "json"
  }
  if (["sh", "bash", "shell", "zsh", "console", "shell-session"].includes(lexer)) {
    return "shell"
  }
  return "text"
}

const NUMBER = /^(?:0[xX][0-9a-fA-F_]+|0[bB][01_]+|0[oO][0-7_]+|\d[\d_]*(?:\.\d[\d_]*)?(?:[eE][+-]?\d+)?[jJn]?|\.\d+)/
const WORD = /^[A-Za-z_$][\w$]*/
const OPERATORS = "+-*/%=<>!&|^~@?"
const PUNCTUATION = "()[]{},:;."

// Highlight a whole block, so a string or comment can span lines; returns one row per line.
function highlight(code: string, lexer: string) {
  const lang = langOf(lexer)
  const rows: Row[] = [[]]
  const push = (text: string, style: Style) => {
    const parts = text.split("\n")
    parts.forEach((part, index) => {
      if (index > 0) {
        rows.push([])
      }
      if (part) {
        const row = rows[rows.length - 1]
        const last = row[row.length - 1]
        if (last !== undefined && last.style === style) {
          last.text += part
        } else {
          row.push({ text: part, style })
        }
      }
    })
  }
  if (lang === "text") {
    push(code, T.text)
    return rows
  }
  let i = 0
  let previousWord = ""
  while (i < code.length) {
    const rest = code.slice(i)
    const ch = code[i]
    if (ch === "\n") {
      push("\n", T.text)
      i++
      continue
    }
    if (ch === " " || ch === "\t") {
      const match = /^[ \t]+/.exec(rest)!
      push(match[0], T.space)
      i += match[0].length
      continue
    }
    // Comments.
    if ((lang === "python" || lang === "shell") && ch === "#") {
      const end = code.indexOf("\n", i)
      const text = end < 0 ? rest : code.slice(i, end)
      push(text, T.comment)
      i += text.length
      continue
    }
    if (lang === "js" && rest.startsWith("//")) {
      const end = code.indexOf("\n", i)
      const text = end < 0 ? rest : code.slice(i, end)
      push(text, T.comment)
      i += text.length
      continue
    }
    if (lang === "js" && rest.startsWith("/*")) {
      const end = code.indexOf("*/", i + 2)
      const text = end < 0 ? rest : code.slice(i, end + 2)
      push(text, T.comment)
      i += text.length
      continue
    }
    // Strings, with Python's prefixes and triple quotes.
    const prefix = lang === "python" ? /^[rRbBuUfF]{0,2}(?=['"])/.exec(rest) : null
    const quoteAt = i + (prefix ? prefix[0].length : 0)
    const quote = code[quoteAt]
    if ((quote === '"' || quote === "'" || (quote === "`" && lang === "js")) && (prefix || quoteAt === i)) {
      const triple = lang === "python" && code.startsWith(quote.repeat(3), quoteAt)
      const close = triple ? quote.repeat(3) : quote
      let j = quoteAt + close.length
      while (j < code.length) {
        if (code[j] === "\\") {
          j += 2
          continue
        }
        if (code.startsWith(close, j)) {
          j += close.length
          break
        }
        if (!triple && quote !== "`" && code[j] === "\n") {
          break
        }
        j++
      }
      const text = code.slice(i, j)
      push(text, lang === "json" && /^\s*:/.test(code.slice(j)) ? T.tag : T.string)
      i = j
      continue
    }
    if (lang === "shell" && ch === "$") {
      const match = /^\$(?:\{[^}]*\}|[A-Za-z_]\w*|[0-9@#?*$!-])/.exec(rest)
      if (match) {
        push(match[0], T.name)
        i += match[0].length
        continue
      }
    }
    const number = /[0-9.]/.test(ch) ? NUMBER.exec(rest) : null
    if (number && !(ch === "." && !/^\.\d/.test(rest))) {
      push(number[0], T.number)
      i += number[0].length
      continue
    }
    if (lang === "python" && ch === "@" && WORD.test(rest.slice(1))) {
      const match = /^@[\w.]+/.exec(rest)!
      push(match[0], T.decorator)
      i += match[0].length
      continue
    }
    const word = WORD.exec(rest)
    if (word) {
      const text = word[0]
      push(text, wordStyle(lang, text, previousWord, code.slice(i + text.length)))
      previousWord = text
      i += text.length
      continue
    }
    if (lang === "shell" && ch === "-") {
      const match = /^--?[\w-]+/.exec(rest)
      if (match) {
        push(match[0], T.name)
        i += match[0].length
        continue
      }
    }
    if (OPERATORS.includes(ch)) {
      const match = /^[+\-*/%=<>!&|^~@?]+/.exec(rest)!
      push(match[0], T.operator)
      i += match[0].length
      previousWord = ""
      continue
    }
    if (PUNCTUATION.includes(ch)) {
      push(ch, T.punctuation)
      i++
      if (ch !== ".") {
        previousWord = ""
      }
      continue
    }
    push(ch, T.text)
    i++
  }
  return rows
}

function wordStyle(lang: Lang, word: string, previous: string, after: string) {
  if (lang === "python") {
    if (previous === "def") {
      return T.func
    }
    if (previous === "class") {
      return T.klass
    }
    if (PY_WORD_OPERATORS.has(word)) {
      return T.operator
    }
    if (PY_KEYWORDS.has(word)) {
      return T.keyword
    }
    if (PY_BUILTINS.has(word)) {
      return T.builtin
    }
    return T.name
  }
  if (lang === "js") {
    if (previous === "class" || previous === "extends" || previous === "interface") {
      return T.klass
    }
    if (JS_CONSTANTS.has(word)) {
      return T.keyword
    }
    if (JS_KEYWORDS.has(word)) {
      return T.keyword
    }
    if (JS_BUILTINS.has(word)) {
      return T.builtin
    }
    return T.name
  }
  if (lang === "json") {
    return word === "true" || word === "false" || word === "null" ? T.keyword : T.name
  }
  if (lang === "shell") {
    if (SH_KEYWORDS.has(word)) {
      return T.keyword
    }
    if (SH_BUILTINS.has(word) && !after.startsWith("=")) {
      return T.builtin
    }
    return T.text
  }
  return T.text
}

export { highlight, langOf }
