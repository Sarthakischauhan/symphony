#!/bin/sh
set -eu
cd "$(dirname "$0")/../.."
python -m PyInstaller --noconfirm --clean --onefile --name symphony \
    --workpath dist/pyinstaller --specpath dist/pyinstaller --copy-metadata symphony-code \
    --collect-all coding_agent --collect-all core_ai --collect-all core_harness \
    --collect-all textual --hidden-import playwright.__main__ \
    --exclude-module pytest --exclude-module setuptools \
    bench/standalone/entry.py
dist/symphony --version
dist/symphony --help >/dev/null
dist/symphony -m coding_agent.cli --version
