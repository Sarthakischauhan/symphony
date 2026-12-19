#!/usr/bin/env bash
set -euo pipefail
test -f coding_agent/web-ui/dist/index.html
flags=()
if [[ "$(uname)" == Linux ]]; then flags+=(--strip); fi
python -m PyInstaller "${flags[@]}" --exclude-module playwright --exclude-module termaid --exclude-module pytest --noconfirm --onedir --name symphony --specpath dist/spec --workpath dist/work \
  --collect-data coding_agent --collect-submodules coding_agent --collect-data core_ai --collect-submodules core_ai --collect-data core_harness --collect-submodules core_harness \
  --collect-data core_server --collect-submodules core_server --collect-data textual --collect-submodules textual --collect-submodules uvicorn \
  --copy-metadata symphony-code --copy-metadata symphony-core \
  --copy-metadata symphony-harness --copy-metadata symphony-server \
  --add-data "$PWD/coding_agent/web-ui/dist:coding_agent/web/dist" \
  --add-data "$PWD/coding_agent/src/coding_agent/addons/plugins/bundled_plugins:coding_agent/addons/plugins/bundled_plugins" \
  packaging/standalone/launcher.py
