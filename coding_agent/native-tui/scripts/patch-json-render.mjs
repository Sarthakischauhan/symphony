// @json-render/tui 0.24.0 says it compiles with scriptc, but scriptc 0.5.2 cannot lower two things in
// its source: Promise.race over an async iterator (stream consumption) and Object.defineProperty on
// the frame's agent list (secret redaction for tui/agent). This client uses neither: it hands each
// card a whole spec and runs no MCP agent. A third rewrite works around prop arrays that lose their
// methods in the native build. A fourth teaches the layout the sizes of Symphony's own parts
// (src/ui/parts), which json-render would otherwise stretch to fill a stack; cards.ts measures them
// the same way. The last two give the renderer's prop resolution Symphony's $computed functions
// (src/ui/functions.ts), which json-render 0.24 has no option for. Rewrite the spots before `scriptc build`, idempotently.
// Remove this script once the published package compiles as it is.

import { readFileSync, writeFileSync } from "node:fs"
import { dirname, join } from "node:path"
import { fileURLToPath } from "node:url"

const root = join(dirname(fileURLToPath(import.meta.url)), "..", "node_modules", "@json-render", "tui")

const patches = [
  {
    // Natively, a prop array can arrive as a value that passes Array.isArray but has no methods
    // (a chart's values crashed with "filter is not a function"); hand components a plain copy.
    files: ["src/components.ts"],
    from: "  if (Object.keys(value).length !== value.length) return undefined;\n  return value;",
    to: "  if (Object.keys(value).length !== value.length) return undefined;\n  return Array.from(value); // symphony: a plain array under scriptc",
  },
  {
    // Node runs the built bundle and scriptc the source, so both learn the sizes.
    files: ["src/layout.ts", "dist/index.mjs"],
    from: '  if (axis === "horizontal") {\n    if (node.type === "Button") return Math.max(4, widthOf(label) + 4);',
    to: [
      '  // symphony: the sizes of its own parts (src/ui/parts)',
      '  if (axis === "horizontal" && node.type === "Badge") return widthOf(label) + 2;',
      '  if (axis === "horizontal" && node.type === "Toggle") return widthOf(label) + (label ? 1 : 0) + 8;',
      '  if (axis === "vertical") {',
      '    if (node.type === "Slider" || node.type === "Rating" || node.type === "Segmented") return label ? 2 : 1;',
      '    if (node.type === "Toggle" || node.type === "Badge" || node.type === "Divider" || node.type === "Steps") return 1;',
      '    if (node.type === "Stat") return (label ? 1 : 0) + 1 + (node.props.delta || node.props.caption ? 1 : 0);',
      '    if (node.type === "Callout") return Math.max(1, wrapTextLines(content, true, Math.max(1, availableColumns - 2)).length);',
      '  }',
      '  if (axis === "horizontal") {\n    if (node.type === "Button") return Math.max(4, widthOf(label) + 4);',
    ].join("\n"),
  },
  {
    files: ["src/renderer.ts", "dist/index.mjs"],
    from: 'import { createAgent } from "tui/agent";',
    to: 'import { createAgent } from "tui/agent";\nimport { FUNCTIONS as SYMPHONY_FUNCTIONS } from "../../../../src/ui/functions.ts"; // symphony',
  },
  {
    files: ["src/renderer.ts", "dist/index.mjs"],
    all: true,
    from: "    stateModel: state,\n",
    to: "    stateModel: state,\n    functions: SYMPHONY_FUNCTIONS, // symphony\n",
  },
  {
    files: ["src/machine.ts"],
    from: "const result = await Promise.race([iterator.next(), canceled]);",
    to: "const result = await iterator.next(); // symphony: no Promise.race under scriptc; cancel marks the stream stale",
  },
  {
    files: ["src/renderer.ts"],
    // The override becomes an object nobody installs: this client runs no tui/agent server.
    from: 'Object.defineProperty(agents, "find", {',
    to: 'void ({ // symphony: no tui/agent server, so no agent list to redact',
  },
]

for (const { files, from, to, all } of patches) for (const file of files) {
  const path = join(root, file)
  const source = readFileSync(path, "utf8")
  if (source.includes(to)) {
    continue
  }
  if (!source.includes(from)) {
    throw new Error(`patch-json-render: ${file} changed upstream; check whether the patch is still needed`)
  }
  writeFileSync(path, all ? source.split(from).join(to) : source.replace(from, to))
}
