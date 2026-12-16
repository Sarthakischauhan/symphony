// Gathers what a platform wheel carries for the native client into dist/native/: the compiled
// binary, the ICU data it reads beside itself, and scriptc's libnode pack (in libnode/) for the
// Node island that draws generate_ui cards. Run after `npm run build`; then build the wheel with
// SYMPHONY_NATIVE_CLIENT=<this directory>/dist/native.
import { cpSync, existsSync, mkdirSync, readdirSync, readFileSync, rmSync } from "node:fs"
import { dirname, join } from "node:path"
import { fileURLToPath } from "node:url"

const root = join(dirname(fileURLToPath(import.meta.url)), "..")
const dist = join(root, "dist")
const out = join(dist, "native")

function fail(message) {
  console.error(`stage-native: ${message}`)
  process.exit(1)
}

const binary = join(dist, "symphony-tui")
if (!existsSync(binary)) {
  fail("no dist/symphony-tui; run `npm run build` first")
}
const icu = readdirSync(dist).filter((name) => /^icudt\d+l\.dat$/.test(name))
if (!icu.length) {
  fail("no ICU data (icudt*.dat) in dist/; the binary cannot run without it")
}
// npm installs the one libnode pack that matches this machine.
const scoped = join(root, "node_modules", "@scriptc")
const packs = existsSync(scoped) ? readdirSync(scoped).filter((name) => name.startsWith("libnode-")) : []
if (packs.length !== 1) {
  fail(`expected one @scriptc/libnode-* pack in node_modules, found ${packs.length}`)
}
const pack = join(scoped, packs[0])
const manifest = JSON.parse(readFileSync(join(pack, "manifest.json"), "utf8"))

rmSync(out, { recursive: true, force: true })
mkdirSync(join(out, "libnode"), { recursive: true })
cpSync(binary, join(out, "symphony-tui"))
for (const name of icu) {
  cpSync(join(dist, name), join(out, name))
}
for (const name of ["manifest.json", manifest.libnode, manifest.bridge, "LICENSE", "SCRIPTC_LICENSE", "THIRD_PARTY_NOTICES"]) {
  if (existsSync(join(pack, name))) {
    cpSync(join(pack, name), join(out, "libnode", name))
  }
}
console.log(`staged ${out}: symphony-tui, ${icu.join(", ")}, libnode/ (${manifest.package} ${manifest.version}, ${manifest.target})`)
