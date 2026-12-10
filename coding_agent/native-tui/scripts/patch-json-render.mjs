// @json-render/tui 0.24.0 says it compiles with scriptc, but scriptc 0.5.2 cannot lower two things in
// its source: Promise.race over an async iterator (stream consumption) and Object.defineProperty on
// the frame's agent list (secret redaction for tui/agent). This client uses neither: it hands each
// card a whole spec and runs no MCP agent. A third rewrite works around prop arrays that lose their
// methods in the native build. Rewrite the spots before `scriptc build`, idempotently.
// Remove this script once the published package compiles as it is.

import { readFileSync, writeFileSync } from "node:fs"
import { dirname, join } from "node:path"
import { fileURLToPath } from "node:url"

const root = join(dirname(fileURLToPath(import.meta.url)), "..", "node_modules", "@json-render", "tui", "src")

const patches = [
  {
    // Natively, a prop array can arrive as a value that passes Array.isArray but has no methods
    // (a chart's values crashed with "filter is not a function"); hand components a plain copy.
    file: "components.ts",
    from: "  if (Object.keys(value).length !== value.length) return undefined;\n  return value;",
    to: "  if (Object.keys(value).length !== value.length) return undefined;\n  return Array.from(value); // symphony: a plain array under scriptc",
  },
  {
    file: "machine.ts",
    from: "const result = await Promise.race([iterator.next(), canceled]);",
    to: "const result = await iterator.next(); // symphony: no Promise.race under scriptc; cancel marks the stream stale",
  },
  {
    file: "renderer.ts",
    // The override becomes an object nobody installs: this client runs no tui/agent server.
    from: 'Object.defineProperty(agents, "find", {',
    to: 'void ({ // symphony: no tui/agent server, so no agent list to redact',
  },
]

for (const { file, from, to } of patches) {
  const path = join(root, file)
  const source = readFileSync(path, "utf8")
  if (source.includes(to)) {
    continue
  }
  if (!source.includes(from)) {
    throw new Error(`patch-json-render: ${file} changed upstream; check whether the patch is still needed`)
  }
  writeFileSync(path, source.replace(from, to))
}
