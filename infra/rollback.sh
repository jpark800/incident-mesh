#!/usr/bin/env bash
# Run make targets on an earlier commit (#160): in a git worktree of that commit, with this
# checkout's .env and the commit's stored build, so they use that commit's Makefile, Terraform code
# and tests. `make rollback` deploys and checks a commit this way; the Rollback workflow plans it
# this way first. The worktree is removed afterward, whether the targets pass or not.
#
#     infra/rollback.sh COMMIT TARGET [TARGET ...]
#
# Run from the repository's root, with ARTIFACTS_BUCKET set to the bucket of stored builds. Targets
# that only plan don't need the build; any other gets it first.
set -euo pipefail

commit=${1:?usage: infra/rollback.sh COMMIT TARGET [TARGET ...]}
shift
test $# -gt 0 || { echo "usage: infra/rollback.sh COMMIT TARGET [TARGET ...]"; exit 2; }

root=$(pwd)
work=$(mktemp -d)
checkout="$work/checkout"
cleanup() {
  git -C "$root" worktree remove --force "$checkout" > /dev/null 2>&1 || true
  rmdir "$work" 2> /dev/null || true
}
trap cleanup EXIT

git worktree add --quiet --detach "$checkout" "$commit"
cp .env "$checkout/.env"

needs_build=no
for target in "$@"; do
  case $target in
    plan-check | *=*) ;;
    *) needs_build=yes ;;
  esac
done
if [ "$needs_build" = yes ]; then
  echo "Getting the stored build of ${commit:0:7}."
  aws s3 cp --only-show-errors "s3://${ARTIFACTS_BUCKET:?}/builds/$commit.tar.gz" - \
    | tar -xzf - -C "$checkout"
fi

# COMMIT is the commit itself: Terraform can add checksums to an older commit's lock files as it
# runs, which would otherwise mark it "-dirty". The providers come from this checkout's cache.
cd "$checkout"
make COMMIT="$commit" TF_PLUGIN_CACHE_DIR="$root/infra/terraform/.plugin-cache" "$@"
