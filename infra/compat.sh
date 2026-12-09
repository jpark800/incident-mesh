#!/usr/bin/env bash
# The compatibility check across one deploy (#161, #175): the last release writes an incident
# waiting for approval and this code reads and finishes it, then the other way round. Each side
# runs in its own checkout with its own dependencies. Without a release yet, there's nothing to
# check against.
set -euo pipefail

tag=$(git describe --tags --abbrev=0 --match 'v*' HEAD 2>/dev/null || true)
if [ -z "$tag" ]; then
  echo "No release tag yet, so nothing to check against."
  exit 0
fi

work=$(mktemp -d)
release="$work/release"
trap 'git worktree remove --force "$release" >/dev/null 2>&1 || true' EXIT
git worktree add --quiet --detach "$release" "$tag"

old() { (cd "$release" && uv run --locked --quiet python -m incimesh.deploy.compat "$@"); }
new() { uv run --locked --quiet python -m incimesh.deploy.compat "$@"; }

echo "$tag writes, this code finishes:"
old write "$work/release-wrote"
new finish "$work/release-wrote"
echo "This code writes, $tag finishes:"
new write "$work/this-wrote"
old finish "$work/this-wrote"
echo "Compatible with $tag both ways."
