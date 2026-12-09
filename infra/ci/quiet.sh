#!/usr/bin/env bash
# Run one deploy step with its output in a log file instead of the workflow's log, which is public
# like the repository (#169). Prints whether the step passed and how long it took; the job copies
# the logs to the artifacts bucket at its end, for `make ci-logs`.
#
#     infra/ci/quiet.sh NAME COMMAND [ARGUMENT ...]
set -uo pipefail

name=$1
shift
logs="${RUNNER_TEMP:?}/logs"
mkdir -p "$logs"
fetch="make ci-logs RUN=${GITHUB_RUN_ID:-?} STEP=${GITHUB_RUN_ATTEMPT:-1}/$name"

start=$(date +%s)
"$@" > "$logs/$name.log" 2>&1
status=$?
took=$(($(date +%s) - start))

if [ "$status" = 0 ]; then
  echo "$name: passed in ${took}s."
  echo "- $name: passed in ${took}s" >> "${GITHUB_STEP_SUMMARY:-/dev/null}"
else
  echo "::error title=$name failed::$name failed after ${took}s. Its log: $fetch"
  echo "- $name: **failed** after ${took}s. Its log: \`$fetch\`" >> "${GITHUB_STEP_SUMMARY:-/dev/null}"
fi
exit "$status"
