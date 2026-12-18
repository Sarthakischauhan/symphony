#!/usr/bin/env bash
set -euo pipefail
test -f coding_agent/web-ui/dist/index.html
python -m PyInstaller --noconfirm --onedir --name symphony --specpath dist/spec --workpath dist/work \
  --collect-all coding_agent --collect-all core_ai --collect-all core_harness \
  --collect-all core_server --collect-all textual --collect-submodules uvicorn \
  --copy-metadata symphony-code --copy-metadata symphony-core \
  --copy-metadata symphony-harness --copy-metadata symphony-server \
  --add-data "$PWD/coding_agent/web-ui/dist:coding_agent/web/dist" \
  --add-data "$PWD/coding_agent/src/coding_agent/addons/plugins/bundled_plugins:coding_agent/addons/plugins/bundled_plugins" \
  packaging/standalone/launcher.py
