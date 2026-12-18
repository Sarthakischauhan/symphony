#!/usr/bin/env bash
set -euo pipefail
version=$(sed -n 's/^version = "\(.*\)"$/\1/p' coding_agent/pyproject.toml)
if [[ "${GITHUB_EVENT_NAME:-}" == release ]]; then
  test "$GITHUB_REF_NAME" = "v$version"
fi
scratch=$(mktemp -d)
trap 'rm -rf "$scratch"' EXIT
tar -xzf "$1" -C "$scratch"
cd "$scratch"
export HOME="$scratch" SYMPHONY_HOME="$scratch/config"
unset PYTHONPATH PYTHONHOME VIRTUAL_ENV
cli="$scratch/symphony/symphony"
test "$("$cli" --version)" = "symphony $version"
"$cli" --help >/dev/null
"$cli" -m coding_agent.cli run --help >/dev/null
"$cli" -m playwright --version
"$cli" plugins list > plugins.txt
grep build-verify plugins.txt
"$cli" themes list
test -s symphony/_internal/coding_agent/web/dist/index.html
