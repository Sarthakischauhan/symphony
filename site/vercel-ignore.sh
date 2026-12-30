#!/bin/sh
# Vercel: exit 0 to skip, nonzero to build.
#
# With sourceFilesOutsideRootDirectory the command can run from the repo
# root, not site/. `git diff -- .` there sees every TUI commit and builds.
# Diff site/ and its canonical documentation inputs from the repo root.
#
# The clone can be one commit deep. `git merge-base` then has no parent,
# prints nothing, and exits 1, which Vercel reads as "build". Deepen until
# the histories meet.
set -u

root=$(git rev-parse --show-toplevel) || exit 1

previous=${VERCEL_GIT_PREVIOUS_SHA:-}
if [ -n "$previous" ]; then
    git cat-file -e "$previous^{commit}" 2>/dev/null || git fetch --no-tags --depth=1 origin "$previous" >/dev/null 2>&1 || exit 1
    git diff --quiet "$previous" HEAD -- "$root/site" "$root/docs"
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
git diff --quiet "$base" HEAD -- "$root/site" "$root/docs"
exit $?
