# Experimental single-file terminal build

From a clean, trusted checkout on Linux, run the following commands.

```sh
uv sync --locked --all-packages
uv run --no-sync --with pyinstaller==6.22.3 sh bench/standalone/build.sh
dist/symphony --workspace .
```

Build separately for each target platform. This experiment embeds CPython
and the terminal dependencies. PyInstaller extracts files at startup. It can
make launch slower. The usual uv installer and update path are unchanged.
Rebuild the executable to update it. The build does not produce signed
releases, bundle Chromium or build the web frontend. Use the regular
installation for the web server, external extensions and browser tools.
Run the binary only on trusted workspaces, with the same permissions and
credential handling as the regular CLI.

The extra entry point supports the CLI, model discovery and Playwright child
processes that normally call Python with `-m`. Smoke checks cover version,
help and CLI re-entry. Also verify an interactive launch with a configured
provider before using a build. Do not publish binaries made from a checkout
containing private resources or local plugins.
