#!/usr/bin/env bash
# The pull request labels (#158, #163): .github/release.yml groups the release notes by them, and
# Release checks the bump against `feature` and `breaking`. Safe to run again: --force updates a
# label that exists.
set -euo pipefail

repo=$(grep '^INCIMESH_GITHUB_REPOSITORY=' .env | cut -d= -f2- || true)
if [ -z "$repo" ]; then
  echo "Set INCIMESH_GITHUB_REPOSITORY in .env first."
  exit 1
fi

label() {
  gh label create "$1" --repo "$repo" --force --color "$2" --description "$3" > /dev/null
  echo "$1: set"
}

label hotfix d93f0b "A fix released from a hotfix branch, or bringing one back to main"
label breaking b60205 "Breaks compatibility: Release allows only major"
label feature 0e8a16 "A new capability: Release refuses patch"
label fix 1d76db "Fixes a bug"
label infrastructure 5319e7 "CI/CD, Terraform or other infrastructure"
label docs 0075ca "Documentation only"
