#!/bin/sh
# Vercel: exit 0 to skip, nonzero to build. Run from the site root.
#
# The clone can be one commit deep. `git merge-base` then has no parent to
# meet the production branch, prints nothing, and exits 1. Vercel treats any
# nonzero exit as "build", so a TUI-only branch still deploys. Deepen this
# branch until the histories meet, then diff this directory.
set -u

previous=${VERCEL_GIT_PREVIOUS_SHA:-}
if [ -n "$previous" ]; then
    git cat-file -e "$previous^{commit}" 2>/dev/null || git fetch --no-tags --depth=1 origin "$previous" >/dev/null 2>&1 || exit 1
    git diff --quiet "$previous" HEAD -- .
    exit $?
fi

if [ "${VERCEL_ENV:-}" != "preview" ]; then
    exit 1
fi

production=${VERCEL_GIT_DEFAULT_BRANCH:-main}
ref=${VERCEL_GIT_COMMIT_REF:-HEAD}
git fetch --no-tags --depth=200 origin "$production" >/dev/null 2>&1 || exit 1
base=$(git merge-base HEAD FETCH_HEAD 2>/dev/null || true)
if [ -z "$base" ]; then
    git fetch --no-tags --deepen=200 origin "$ref" >/dev/null 2>&1 || exit 1
    git fetch --no-tags --depth=200 origin "$production" >/dev/null 2>&1 || exit 1
    base=$(git merge-base HEAD FETCH_HEAD 2>/dev/null || true)
fi
if [ -z "$base" ]; then
    exit 1
fi
git diff --quiet "$base" HEAD -- .
exit $?
