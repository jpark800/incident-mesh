"""What a release tags and its version (#158, #163, #183). The Release workflow runs this on `main`
or a `hotfix/*` branch, then tags and publishes what it found; this module changes nothing.

    python -m incimesh.deploy.release plan BUMP BRANCH [--ref REF] [--output FILE]

The commit is the last successful staging deployment on GitHub. It must be on the branch, whose tip
is REF (HEAD by default), contain the latest release, and not be released yet. The version is the
previous release's with BUMP applied, or `v0.1.0` for the first. A hotfix branch takes `patch` only,
and must start from the latest release. Since the previous release, a pull request labeled `feature`
rules out `patch`, and one labeled `breaking` rules out all but `major`. With --output, it appends
`version`, `commit`, `previous` and `hotfix` to FILE for the workflow.
"""

import argparse
import json
import re
import subprocess
import sys
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass
from typing import Any

FIRST = "v0.1.0"
BUMPS = ("patch", "minor", "major")
TAG = re.compile(r"v(\d+)\.(\d+)\.(\d+)")
MERGE = re.compile(r"Merge pull request #(\d+) from ")


class Refused(Exception):
    """A release the rules don't allow; the message says why."""


@dataclass(frozen=True)
class Deployment:
    commit: str
    state: str


@dataclass
class Plan:
    version: str
    commit: str
    previous: str | None
    hotfix: bool
    pull_requests: list[int]
    notes: list[str]


def parse(tag: str) -> tuple[int, int, int] | None:
    found = TAG.fullmatch(tag)
    return (int(found[1]), int(found[2]), int(found[3])) if found else None


def latest(tags: Iterable[str]) -> str | None:
    """The highest `vX.Y.Z` tag, or None."""
    versions = {tag: version for tag in tags if (version := parse(tag))}
    return max(versions, key=versions.__getitem__) if versions else None


def bumped(previous: str | None, bump: str) -> str:
    """The version after `previous`, or the first version."""
    if previous is None:
        return FIRST
    found = parse(previous)
    if found is None:
        raise ValueError(f"{previous!r} isn't a vX.Y.Z tag")
    major, minor, patch = found
    if bump == "major":
        return f"v{major + 1}.0.0"
    if bump == "minor":
        return f"v{major}.{minor + 1}.0"
    return f"v{major}.{minor}.{patch + 1}"


def pull_requests(subjects: Iterable[str]) -> list[int]:
    """The pull requests named by merge commits' subjects, in number order."""
    return sorted(int(found[1]) for subject in subjects if (found := MERGE.match(subject)))


def listed(numbers: list[int]) -> str:
    names = ", ".join(f"#{number}" for number in numbers)
    return f"Pull request {names} is" if len(numbers) == 1 else f"Pull requests {names} are"


def check_bump(bump: str, labels: dict[int, set[str]]) -> None:
    breaking = [number for number in sorted(labels) if "breaking" in labels[number]]
    if breaking and bump != "major":
        raise Refused(f"{listed(breaking)} labeled breaking, so only major is allowed.")
    features = [number for number in sorted(labels) if "feature" in labels[number]]
    if features and bump == "patch":
        raise Refused(f"{listed(features)} labeled feature, so patch isn't allowed: use minor.")


def last_success(deployments: Iterable[Deployment]) -> tuple[Deployment, list[Deployment]]:
    """The newest successful deployment, and the newer ones that didn't succeed."""
    newer: list[Deployment] = []
    for deployment in deployments:
        if deployment.state == "success":
            return deployment, newer
        newer.append(deployment)
    raise Refused("No staging deployment has succeeded yet, so there's nothing to release.")


def git(*args: str) -> str:
    return subprocess.run(["git", *args], check=True, capture_output=True, text=True).stdout


def contains(newer: str, older: str) -> bool:
    """Whether `older` is in `newer`'s history."""
    found = subprocess.run(
        ["git", "merge-base", "--is-ancestor", older, newer], capture_output=True
    )
    return found.returncode == 0


def gh(path: str) -> Any:
    found = subprocess.run(["gh", "api", path], check=True, capture_output=True, text=True)
    return json.loads(found.stdout)


def deployments() -> Iterator[Deployment]:
    """Staging's deployments on GitHub, newest first, each in its current state."""
    for item in gh("repos/{owner}/{repo}/deployments?environment=staging&per_page=100"):
        statuses = gh(f"repos/{{owner}}/{{repo}}/deployments/{item['id']}/statuses?per_page=1")
        yield Deployment(item["sha"], statuses[0]["state"] if statuses else "none")


def labels(number: int) -> set[str]:
    return {label["name"] for label in gh(f"repos/{{owner}}/{{repo}}/issues/{number}")["labels"]}


def plan(
    bump: str,
    branch: str,
    ref: str = "HEAD",
    listing: Callable[[], Iterable[Deployment]] = deployments,
    labeled: Callable[[int], set[str]] = labels,
) -> Plan:
    if bump not in BUMPS:
        raise Refused(f"The bump is patch, minor or major, not {bump!r}.")
    hotfix = branch.startswith("hotfix/")
    if not hotfix and branch != "main":
        raise Refused(f"Release runs on main or a hotfix/* branch, not {branch}.")
    if hotfix and bump != "patch":
        raise Refused(f"A hotfix branch releases with patch only, not {bump}.")

    deployment, newer = last_success(listing())
    commit = deployment.commit
    short = commit[:7]
    if not contains(ref, commit):
        raise Refused(
            f"{short}, staging's last successful deployment, isn't on {branch}. Deploy {branch}"
            " to staging first."
        )
    released = [tag for tag in git("tag", "--points-at", commit).split() if parse(tag)]
    if released:
        raise Refused(f"{short} is already released, as {released[0]}.")

    tags = git("tag", "--list", "v*").split()
    previous = latest(tags)
    if hotfix:
        started = latest(git("tag", "--merged", ref, "--list", "v*").split())
        if started is None:
            raise Refused(f"{branch} doesn't start from a release tag.")
        if started != previous:
            raise Refused(
                f"{branch} starts from {started}, but the latest release is {previous}: only"
                " the latest release gets hotfixes."
            )
    if previous is not None and not contains(commit, previous):
        raise Refused(
            f"{short} doesn't contain {previous}, the latest release. If {previous} is a hotfix,"
            " merge its pull request into main and let it deploy first."
        )

    # From the latest tag, so the version never exists yet.
    version = bumped(previous, bump)
    since = f"{previous}..{commit}" if previous else commit
    numbers = pull_requests(git("log", "--merges", "--format=%s", since).splitlines())
    notes = [
        f"A newer staging deployment, of {later.commit[:7]}, is {later.state}; this release tags"
        f" {short}, the last that succeeded."
        for later in newer
    ]
    if previous is None:
        notes.append(f"The first release is {FIRST}, whatever the bump.")
    else:
        check_bump(bump, {number: labeled(number) for number in numbers})
    return Plan(version, commit, previous, hotfix, numbers, notes)


def main(
    argv: Sequence[str] | None = None,
    listing: Callable[[], Iterable[Deployment]] = deployments,
    labeled: Callable[[int], set[str]] = labels,
) -> int:
    parser = argparse.ArgumentParser(prog="python -m incimesh.deploy.release")
    commands = parser.add_subparsers(dest="command", required=True)
    planning = commands.add_parser("plan")
    planning.add_argument("bump")
    planning.add_argument("branch")
    planning.add_argument("--ref", default="HEAD")
    planning.add_argument("--output")
    try:
        args = parser.parse_args(argv)
    except SystemExit as exit:
        return 0 if exit.code == 0 else 2
    try:
        found = plan(args.bump, args.branch, args.ref, listing, labeled)
    except Refused as error:
        print(error, file=sys.stderr)
        return 1
    since = ", ".join(f"#{number}" for number in found.pull_requests) or "none"
    print(f"{found.version} on {found.commit[:7]}, staging's last successful deployment.")
    print(f"Previous release: {found.previous or 'none'}. Pull requests since: {since}.")
    for note in found.notes:
        print(note)
    if args.output:
        with open(args.output, "a") as output:
            output.write(
                f"version={found.version}\ncommit={found.commit}\n"
                f"previous={found.previous or ''}\nhotfix={str(found.hotfix).lower()}\n"
            )
    return 0


if __name__ == "__main__":
    sys.exit(main())
