#!/bin/sh
# Vercel: exit 0 to skip, nonzero to build. Run from the site root.
set -u

previous=${VERCEL_GIT_PREVIOUS_SHA:-}
if [ -n "$previous" ]; then
    git diff --quiet "$previous" HEAD -- .
    exit $?
fi

# On a branch's first preview compare with its production-branch merge base,
# not just HEAD^: a push can contain several commits, including site changes.
if [ "${VERCEL_ENV:-}" = "preview" ]; then
    production=${VERCEL_GIT_DEFAULT_BRANCH:-main}
    git fetch --no-tags --depth=200 origin "$production" >/dev/null 2>&1 || exit 1
    base=$(git merge-base HEAD FETCH_HEAD) || exit 1
    git diff --quiet "$base" HEAD -- .
    exit $?
fi

# If history is unavailable, do not risk skipping a real site change.
exit 1
