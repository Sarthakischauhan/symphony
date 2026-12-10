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
| `src/cards.ts` | Lays out `show_ui` cards (json-render specs) in the transcript: their height, keys and theme |
| `src/genui.ts` | Runs and draws the cards with `@json-render/tui`, loaded the first time a card shows |
| `src/screens.ts` | Draws the modal screens the server lays out (`web/screens.py`), scrolls them and dims what is under them |
| `src/api.ts` | HTTP and SSE client for the server |
| `src/state.ts` | Run state and transcript model; a port of `tui/events.py`'s presenter |
| `src/view.ts` | Draws every region at the cells the Textual layout uses |
| `src/markdown.ts`, `src/highlight.ts` | Assistant Markdown as Rich renders it, and code highlighting |
| `src/palette.ts` | `tui/theme.toml`'s palette and the widgets' literal colors |
| `src/widgets/` | Live widgets drawn as cards in the transcript (the `widget` tool and `generative_ui` forms) |
| `src/expr.ts` | The interpreter for widgets' `{{expressions}}`; agent text never runs as code |

### Adding a widget component

Each component is one file. A display block (`src/widgets/display/`) exports a `DisplayKind`: its `layout` (`card` boxes sit side by side, `inline` ones share a line, `line` ones take full rows), `parse` to check and normalize the agent's object, and `render` to draw rows at a width. A control (`src/widgets/controls/`) exports a `ControlKind`: its first value, how it draws, how ←/→ and Space change it, its value in expressions, and what it submits. Both contracts live in `src/widgets/kit.ts` with the shared tones and gradients. Register the component by type name in `src/widgets/registry.ts`, then allow the type in `coding_agent/tools/generative_ui.py` (`UIBlock` or `UIField.type`) so the server accepts it.

See the [CLI reference](../../docs/reference.md#symphony-serve-and-symphony-attach) and `plan.md` for what the client does not draw yet.

## Generative UI and the native build

`show_ui` cards run on `@json-render/tui` 0.24.0, pinned, which asks for `tui ^0.2.1`; this client
runs it on `tui` 0.4.1, so `.npmrc` sets `legacy-peer-deps`. `npm run build` first runs
`scripts/patch-json-render.mjs`, which rewrites the two spots of the package's source that scriptc 0.5.2
cannot compile (stream consumption with `Promise.race`, and the agent-list override for `tui/agent`);
this client uses neither. zod and json-render's core do not compile natively yet, so scriptc runs them
in a Node island from the `@scriptc/libnode-linux-x64-gnu` pack (a dev dependency; macOS arm64 needs
`@scriptc/libnode-darwin-arm64`). The binary loads that library from `node_modules` the first time a
card shows, so a compiled client still needs the checkout's `node_modules`; a session without cards
never starts Node. Without the pack, cards are drawn as a short note and a waiting one is answered as
a text question.
