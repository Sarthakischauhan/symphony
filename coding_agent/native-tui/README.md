# Symphony native terminal client

The terminal client that `symphony` starts, built with Vercel's [`tui`](https://github.com/vercel-labs/tui) and compiled to one native executable with [scriptc](https://www.npmjs.com/package/scriptc). It is a client of the local Symphony server: it follows a session's events over SSE (`GET /api/sessions/<id>/events`) sends prompts, answers and interrupts to the run routes, and asks the server's terminal routes for slash commands, menus, saved history and tool card bodies. It draws the screen cell for cell as the Textual interface (`coding_agent/tui`) does.

```sh
npm ci
npm test               # markdown, presenter and screen tests
npm run dev            # needs SYMPHONY_SERVER_URL and SYMPHONY_SERVER_TOKEN; `symphony` sets them
npm run build          # dist/symphony-tui, which `symphony` prefers
```

### Generative UI experiment

Run `npm run demo:generative` for a standalone rollout tuner inspired by [bypane](https://github.com/vladzima/bypane). Use ↑/↓ to select a slider, ←/→ to adjust it, and Enter to display the chosen state. This is a local prototype: values are illustrative, and it does not connect to the agent, send a prompt, or execute generated code. The reusable slider accepts a declarative spec in `src/generative.ts`.

Needs Node 24+; the build needs clang and a linker. npm 11 asks before running scriptc's postinstall, which links its bundled toolchain: `npm install-scripts approve scriptc`, or run `node node_modules/scriptc/scripts/install-native.mjs`.

| File | What it holds |
| --- | --- |
| `src/main.ts` | The app loop, keys, mouse, the composer, slash commands and the turn queue |
| `src/menu.ts` | The menu above the composer: commands, pickers, `@` files and question choices |
| `src/tools.ts` | Tool card labels, headers and summaries |
| `src/screens.ts` | Draws the modal screens the server lays out (`web/screens.py`), scrolls them and dims what is under them |
| `src/api.ts` | HTTP and SSE client for the server |
| `src/state.ts` | Run state and transcript model; a port of `tui/events.py`'s presenter |
| `src/view.ts` | Draws every region at the cells the Textual layout uses |
| `src/markdown.ts`, `src/highlight.ts` | Assistant Markdown as Rich renders it, and code highlighting |
| `src/palette.ts` | `tui/theme.toml`'s palette and the widgets' literal colors |

See the [CLI reference](../../docs/reference.md#symphony-serve-and-symphony-attach) and `plan.md` for what the client does not draw yet.
