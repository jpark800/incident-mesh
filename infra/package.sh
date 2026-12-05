#!/bin/sh
# Builds the two zips the AWS stacks deploy, for arm64 Linux, with no Docker (#116):
#
#   dist/lambda.zip   the API, jobs and action adapter Lambdas
#   dist/agent.zip    the agent on AgentCore Runtime, which also holds fastembed and the
#                     cross-encoder of the relevance step (#105), so the Lambdas stay small
#
# Both hold the incimesh package, the AWS sources file and the scenarios. Wheels must be built for
# manylinux_2_28 or older: Lambda and AgentCore Runtime run Amazon Linux 2023.
set -eu
cd "$(dirname "$0")/.."

RELEVANCE_MODEL="Xenova/ms-marco-MiniLM-L-6-v2"
build=dist
rm -rf "$build/lambda" "$build/agent" "$build/lambda.zip" "$build/agent.zip"
mkdir -p "$build"

install() {
  target=$1
  shift
  uv export --quiet --frozen --no-default-groups --no-emit-project --no-hashes "$@" \
    -o "$build/requirements.txt"
  # The console scripts' first line names the interpreter given here. Without it, a build run
  # under `uv run --with` names a temporary environment, so every build differs.
  uv pip install --quiet --target "$target" --python "$PWD/.venv/bin/python" \
    --python-platform aarch64-manylinux_2_28 --python-version 3.12 --only-binary=:all: \
    -r "$build/requirements.txt"
  mkdir -p "$target/config"
  cp -R incimesh "$target/incimesh"
  cp -R config/aws "$target/config/aws"
  cp -R scenarios "$target/scenarios"
  find "$target" -name __pycache__ -type d -prune -exec rm -rf {} +
}

install "$build/lambda"
install "$build/agent" --group embeddings
cat > "$build/agent/main.py" <<'PY'
"""The agent's entry point on AgentCore Runtime (#116). Paths in the configuration are relative to
the zip's root. The relevance model is bundled in the zip, so fastembed never downloads it."""

import os
from pathlib import Path

root = Path(__file__).resolve().parent
os.chdir(root)
os.environ.setdefault("FASTEMBED_CACHE_PATH", str(root / "models"))
os.environ.setdefault("HF_HUB_OFFLINE", "1")

from incimesh.app.agent import app  # noqa: E402

if __name__ == "__main__":
    app.run()
PY
FASTEMBED_CACHE_PATH="$build/agent/models" uv run --quiet --group embeddings python -c \
  "from fastembed.rerank.cross_encoder import TextCrossEncoder; TextCrossEncoder('$RELEVANCE_MODEL')"
# The cache's files are symlinks into its blobs, and AgentCore Runtime doesn't keep symlinks from
# the zip (checked 2026-12-03), so each link is replaced by the file it points to.
for link in $(find "$build/agent/models" -path '*/snapshots/*' -type l); do
  cp -L "$link" "$link.file"
  mv "$link.file" "$link"
done
rm -rf "$build/agent/models/blobs" "$build/agent/models/.locks" "$build/agent/models"/models--*/blobs
test -z "$(find "$build/agent" -type l)"

# Fixed timestamps, so an unchanged build gives the same zip and Terraform has nothing to update.
for name in lambda agent; do
  find "$build/$name" -exec touch -h -t 202601010000 {} +
  (cd "$build/$name" && find . -type f -o -type l | LC_ALL=C sort | zip -qX -y "../$name.zip" -@)
done
ls -lh "$build/lambda.zip" "$build/agent.zip" | awk '{print $5, $NF}'
