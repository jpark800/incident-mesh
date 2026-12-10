#!/usr/bin/env bash
# Write .env from the `staging` environment's secrets and variables, which the job passes in under
# the same names (#157), so the Makefile reads it as it does on a Mac. Prints no value.
set -euo pipefail

required=(AWS_REGION OPENROUTER_API_KEY INCIMESH_BUDGET_EMAIL)
optional=(INCIMESH_SENDER_EMAIL INCIMESH_SLACK_CHANNEL SLACK_AWS_BOT_TOKEN SLACK_AWS_SIGNING_SECRET GOOGLE_CLIENT_ID
  GOOGLE_CLIENT_SECRET)

missing=()
for name in "${required[@]}"; do
  [ -n "${!name:-}" ] || missing+=("$name")
done
if [ ${#missing[@]} -gt 0 ]; then
  echo "::error::The staging environment lacks ${missing[*]}. See 'make github-secrets' in docs/README.md."
  exit 1
fi

umask 077
: > .env
for name in "${required[@]}" "${optional[@]}"; do
  printf '%s=%s\n' "$name" "${!name:-}" >> .env
done
echo "Wrote .env: ${#required[@]} required settings, and $(grep -c '=.' .env) set in all."
