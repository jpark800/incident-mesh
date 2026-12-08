#!/usr/bin/env bash
# Adds the self-hosted Langfuse's settings to .env, each only if .env doesn't have it yet (#155).
# Passwords and keys are random and never printed. Run by `make langfuse-env`.
#
# It refuses to go on while .env points the Langfuse SDK at another address: comment out the old
# LANGFUSE_PUBLIC_KEY, LANGFUSE_SECRET_KEY and LANGFUSE_BASE_URL first.
set -euo pipefail

env_file=${1:-.env}
touch "$env_file"

current=$(grep -E '^LANGFUSE_BASE_URL=' "$env_file" | cut -d= -f2- || true)
if [ -n "$current" ] && [ "$current" != "http://localhost:3100" ]; then
	echo "$env_file sets LANGFUSE_BASE_URL to another address. Comment out its LANGFUSE_* keys first." >&2
	exit 1
fi
if grep -qE '^LANGFUSE_(PUBLIC|SECRET)_KEY=.' "$env_file" && [ -z "$current" ]; then
	echo "$env_file has Langfuse keys without LANGFUSE_BASE_URL, which means Langfuse Cloud." \
		"Comment them out first." >&2
	exit 1
fi

add() {
	if ! grep -qE "^$1=" "$env_file"; then
		printf '%s=%s\n' "$1" "$2" >>"$env_file"
		echo "Added $1"
	fi
}

hex() { openssl rand -hex "$1"; }

if ! grep -q 'Self-hosted Langfuse' "$env_file"; then
	printf '\n# Self-hosted Langfuse (#155), made by `make langfuse-env`.\n' >>"$env_file"
fi
add LANGFUSE_BASE_URL http://localhost:3100
add LANGFUSE_PUBLIC_KEY "pk-lf-$(hex 16)"
add LANGFUSE_SECRET_KEY "sk-lf-$(hex 24)"
add LANGFUSE_LOCAL_SALT "$(hex 32)"
add LANGFUSE_LOCAL_ENCRYPTION_KEY "$(hex 32)"
add LANGFUSE_LOCAL_NEXTAUTH_SECRET "$(hex 32)"
add LANGFUSE_LOCAL_POSTGRES_PASSWORD "$(hex 24)"
add LANGFUSE_LOCAL_CLICKHOUSE_PASSWORD "$(hex 24)"
add LANGFUSE_LOCAL_REDIS_PASSWORD "$(hex 24)"
add LANGFUSE_LOCAL_MINIO_PASSWORD "$(hex 24)"
add LANGFUSE_LOCAL_USER_PASSWORD "$(hex 16)"
