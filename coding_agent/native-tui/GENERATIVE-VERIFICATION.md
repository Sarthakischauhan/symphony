# Generative UI experiment: verification

This is a standalone, illustrative prototype, not an agent-connected generative UI. It does not submit a prompt or execute model-generated code.

## Reproduce manually

From `coding_agent/native-tui`, run `npm ci` and `npm run demo:generative` (Node 24 or newer). Select sliders with ↑/↓, adjust with ←/→, press Enter to show the selected state, change a value to clear that state, and press q to exit. No server, credentials, or network inference are required after dependencies are installed.

## Checks performed

- `npm test`: 6 passed. Includes limits, fractional increments, Unicode and narrow slider layout, Markdown, and existing native client screen tests.
- `npm run build`: passed, with existing scriptc warnings. This builds the regular native client, not the standalone Node demo.
- Real 80×24 pseudo-terminal: started `node src/generative-demo.ts` with isolated HOME; used arrow keys to change replicas from 3 to 4 and traffic from 20% to 25%, applied, adjusted again, and quit. All visible states and exit status were asserted. The recording reconstructs terminal cells, not a desktop capture.
- `uv run ruff check .`: passed.
- `uv run pytest`: stopped after about 153 seconds, after reaching 57%; the full Python suite did not complete and is not verified.
- `npm run typecheck`: could not run: the existing package script references a missing `tsconfig.json` (TS5057).

The prototype has not been tested against live model output, server integration, mouse interaction, or a compiled standalone demo. These are outside its current scope.
