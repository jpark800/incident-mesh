#!/usr/bin/env bash
# Copy the deploy's settings from .env into the repository's `staging` environment on GitHub
# (#166, #172), never printing a value: the secrets the Makefile reads, the deploy role's ARN from
# bootstrap, and the AWS region as a variable. Run `make bootstrap` first, and make the environment
# on GitHub (docs/CICD.md). gh needs the repository's Environments permission.
set -euo pipefail

setting() { grep "^$1=" .env | cut -d= -f2- || true; }

repo=$(setting INCIMESH_GITHUB_REPOSITORY)
if [ -z "$repo" ]; then
  echo "Set INCIMESH_GITHUB_REPOSITORY in .env first."
  exit 1
fi

# GitHub encrypts an environment's secrets with that environment's key, so the environment comes
# first.
if ! gh api "repos/$repo/environments/staging" --silent 2> /dev/null; then
  echo "$repo has no staging environment that gh can see. Add it first (docs/CICD.md, "Setting up GitHub (once)", step 2)."
  exit 1
fi

for name in OPENROUTER_API_KEY INCIMESH_BUDGET_EMAIL INCIMESH_SENDER_EMAIL INCIMESH_SLACK_CHANNEL \
  SLACK_AWS_BOT_TOKEN SLACK_AWS_SIGNING_SECRET GOOGLE_CLIENT_ID GOOGLE_CLIENT_SECRET; do
  value=$(setting "$name")
  if [ -z "$value" ]; then
    echo "$name: not in .env, skipped"
    continue
  fi
  printf '%s' "$value" | gh secret set "$name" --env staging --repo "$repo" > /dev/null
  echo "$name: set"
done

role=$(terraform -chdir=infra/terraform/bootstrap output -raw deploy_role_arn)
printf '%s' "$role" | gh secret set AWS_DEPLOY_ROLE_ARN --env staging --repo "$repo" > /dev/null
echo "AWS_DEPLOY_ROLE_ARN: set, from bootstrap"

gh variable set AWS_REGION --env staging --repo "$repo" --body "$(setting AWS_REGION)" > /dev/null
echo "AWS_REGION: set, as a variable"
