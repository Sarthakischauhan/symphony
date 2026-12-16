# Symphony native terminal client

The terminal client that `symphony` starts, built with Vercel's [`tui`](https://github.com/vercel-labs/tui) and compiled to one native executable with [scriptc](https://www.npmjs.com/package/scriptc). It is a client of the local Symphony server: it follows a session's events over SSE (`GET /api/sessions/<id>/events`) sends prompts, answers and interrupts to the run routes, and asks the server's terminal routes for slash commands, menus, saved history and tool card bodies. It draws the screen cell for cell as the Textual interface (`coding_agent/tui`) does.

```sh
npm ci
npm test               # markdown, presenter and screen tests
npm run dev            # needs SYMPHONY_SERVER_URL and SYMPHONY_SERVER_TOKEN; `symphony` sets them
npm run build          # dist/symphony-tui, which `symphony` prefers
```

Needs Node 24+; the build needs clang and a linker. npm 11 asks before running scriptc's postinstall, which links its bundled toolchain: `npm install-scripts approve scriptc`, or run `node node_modules/scriptc/scripts/install-native.mjs`.

| File | What it holds |
| --- | --- |
| `src/main.ts` | The app loop, keys, mouse, the composer, slash commands and the turn queue |
| `src/menu.ts` | The menu above the composer: commands, pickers, `@` files and question choices |
| `src/tools.ts` | Tool card labels, headers and summaries |
| `src/ui/cards.ts` | Lays out `generate_ui` cards (json-render specs of parts) in the transcript: their height, keys and theme |
| `src/ui/render.ts` | Runs and draws the cards with `@json-render/tui` and Symphony's parts, loaded the first time a card shows |
| `src/ui/parts/` | Symphony's own parts: Slider, Rating, Segmented, Toggle (`inputs.ts`), Stat, Badge, Steps, Divider, Callout (`display.ts`) |
| `src/ui/functions.ts`, `src/ui/expr.ts` | `{"$calc": ...}` props and their interpreter; agent text never runs as code |
| `src/screens.ts` | Draws the modal screens the server lays out (`web/screens.py`), scrolls them and dims what is under them |
| `src/images.ts` | Images pasted or dropped as file paths, read into data URLs for the run |
| `src/api.ts` | HTTP and SSE client for the server |
| `src/state.ts` | Run state and transcript model; a port of `tui/events.py`'s presenter |
| `src/view.ts` | Draws every region at the cells the Textual layout uses |
| `src/markdown.ts`, `src/highlight.ts` | Assistant Markdown as Rich renders it, and code highlighting |
| `src/palette.ts` | `tui/theme.toml`'s palette and the widgets' literal colors |

### Adding a part

A part is a json-render component renderer in `src/ui/parts/`: inputs go through `drawControl`
(`control.ts`), which takes the keys and clicks and keeps the value in the card's state when it is
bound with `$bindState`. Register it by type name in `src/ui/parts/index.ts`, give it a size in
`measure` (`src/ui/cards.ts`) and in `scripts/patch-json-render.mjs`, and list it in
`coding_agent/addons/ui/parts.py` so the server accepts it. A component (a named group of parts) needs
no client change: see `coding_agent/addons/ui/components.py`.

See the [CLI reference](../../docs/reference.md#symphony-serve-and-symphony-attach) and `plan.md` for what the client does not draw yet.

## Generative UI and the native build

`generate_ui` cards run on `@json-render/tui` 0.24.0, pinned, which asks for `tui ^0.2.1`; this client
runs it on `tui` 0.4.1, so `.npmrc` sets `legacy-peer-deps`. `npm install` and
`npm run build` run `scripts/patch-json-render.mjs`, which rewrites the spots of the package's source
that scriptc 0.5.2 cannot compile (stream consumption with `Promise.race`, and the agent-list override
for `tui/agent`; this client uses neither), and teaches json-render's layout and prop resolution, in
both its source and its bundle, the sizes of Symphony's parts and the `calc` function. zod and json-render's core do not compile natively yet, so scriptc runs them
in a Node island from scriptc's libnode pack (optional dependencies for Linux x64, macOS arm64 and
macOS x64; npm installs the one that matches the machine). The binary loads that library the first time a card shows (a
session without cards never starts Node): from the `node_modules` it was built in, or from
`SCRIPTC_LIBNODE`, which `symphony` sets to a `libnode/` folder beside the binary. Without the pack,
cards are drawn as a short note and a waiting one is answered as a text question. The binary also
reads the ICU data (`icudt*.dat`) that the build puts beside it.

### Platform wheels

`node scripts/stage-native.mjs`, after `npm run build`, gathers the binary, its ICU data and the
libnode pack into `dist/native/`. Building `symphony-code` with `SYMPHONY_NATIVE_CLIENT` set to that
folder and `SYMPHONY_WHEEL_PLATFORM` to the wheel's platform tag puts them in the wheel as
`coding_agent/native/` and tags it `py3-none-<platform>`; `hatch_build.py` refuses an incomplete
folder. The release workflow (`publish-code.yml`) builds them for Linux x64 (in the
`manylinux_2_34` image, checking the binary needs no newer glibc), macOS arm64 and macOS x64, next to
the pure wheel, which has no client.
