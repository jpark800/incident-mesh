"""Which commit a rollback redeploys (#160, #177). Each time a deploy's health, dashboard and
contract checks pass on staging, a record of the commit goes in the artifacts bucket under
`staging/passed/`. A rollback redeploys the newest such commit other than the one it replaces, or a
tag or commit it is given, if its build is still stored. After a rollback, whose check is shorter
(#178), the commit is recorded again, as the newest, only if it passed a deploy's checks before.

    python -m incimesh.deploy.rollback record BUCKET COMMIT [--again]
    python -m incimesh.deploy.rollback target BUCKET API_URL [REF] [--failed COMMIT]

`target` prints the commit. Without REF, it skips FAILED, the commit a deploy just failed on, or
else the commit staging reports running.
"""

import argparse
import json
import re
import subprocess
import sys
from collections.abc import Callable, Iterator, Sequence
from datetime import UTC, datetime
from typing import Any

from botocore.exceptions import ClientError

from incimesh.deploy.check_staging import CheckFailed, fetch

PASSED = "staging/passed/"
BUILDS = "builds/"
STAMP = "%Y%m%dT%H%M%S.%fZ"
COMMIT = re.compile(r"[0-9a-f]{40}")


class RollbackError(Exception):
    pass


def record(s3: Any, bucket: str, commit: str, now: datetime) -> str:
    """Record that `commit` passed on staging at `now`; returns the record's key."""
    if not COMMIT.fullmatch(commit):
        raise RollbackError(
            f"{commit!r} isn't a commit a rollback can return to: only a clean checkout's full"
            " commit is"
        )
    key = f"{PASSED}{now.astimezone(UTC).strftime(STAMP)}-{commit}"
    s3.put_object(Bucket=bucket, Key=key, Body=b"")
    return key


def again(s3: Any, bucket: str, commit: str, now: datetime) -> str | None:
    """After a rollback to `commit`: record it again if it passed before, so it is the newest a
    later rollback returns to; returns the record's key, or None if it never passed."""
    if commit not in passed(s3, bucket):
        return None
    return record(s3, bucket, commit, now)


def keys(s3: Any, bucket: str, prefix: str) -> Iterator[str]:
    for page in s3.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=prefix):
        for item in page.get("Contents", []):
            if "Key" in item:
                yield item["Key"]


def passed(s3: Any, bucket: str) -> list[str]:
    """The commits that passed on staging, newest first."""
    return [key.rsplit("-", 1)[1] for key in sorted(keys(s3, bucket, PASSED), reverse=True)]


def stored(s3: Any, bucket: str, commit: str) -> bool:
    try:
        s3.head_object(Bucket=bucket, Key=f"{BUILDS}{commit}.tar.gz")
    except ClientError as error:
        if error.response.get("Error", {}).get("Code") in ("404", "NoSuchKey", "NotFound"):
            return False
        raise
    return True


def resolve(ref: str) -> str:
    """The full commit a tag or commit names in this repository."""
    found = subprocess.run(
        ["git", "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"],
        capture_output=True,
        text=True,
    )
    if found.returncode != 0:
        raise RollbackError(
            f"No tag or commit named {ref!r} here. Fetch it first: git fetch --tags"
        )
    return found.stdout.strip()


def running(api: str) -> str | None:
    """The commit staging's API reports, or None if it doesn't answer."""
    try:
        _, body = fetch(f"{api}/api/health")
        commit = json.loads(body).get("commit")
    except (CheckFailed, ValueError):
        return None
    return commit if isinstance(commit, str) else None


def target(
    s3: Any,
    bucket: str,
    api: str,
    ref: str = "",
    failed: str = "",
    reported: Callable[[str], str | None] = running,
) -> str:
    """The commit to redeploy: REF's, or the newest that passed other than FAILED or, without it,
    other than the one staging runs now."""
    if ref:
        commit = resolve(ref)
    else:
        skip = failed or reported(api)
        found = [commit for commit in passed(s3, bucket) if commit != skip]
        if not found:
            besides = f" other than {skip[:7]}" if skip else ""
            raise RollbackError(
                f"No commit{besides} has passed on staging yet, so there's nothing to roll back to."
            )
        commit = found[0]
    if not stored(s3, bucket, commit):
        raise RollbackError(
            f"No stored build for {commit[:7]}: builds are kept for 90 days from the deploy that"
            " made them."
        )
    return commit


def main(argv: Sequence[str] | None = None, s3: Any = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m incimesh.deploy.rollback")
    commands = parser.add_subparsers(dest="command", required=True)
    recording = commands.add_parser("record")
    recording.add_argument("bucket")
    recording.add_argument("commit")
    recording.add_argument("--again", action="store_true")
    choosing = commands.add_parser("target")
    choosing.add_argument("bucket")
    choosing.add_argument("api")
    choosing.add_argument("ref", nargs="?", default="")
    choosing.add_argument("--failed", default="")
    try:
        args = parser.parse_args(argv)
    except SystemExit as exit:
        return 0 if exit.code == 0 else 2
    if s3 is None:
        import boto3

        s3 = boto3.client("s3")
    try:
        if args.command == "record" and args.again:
            key = again(s3, args.bucket, args.commit, datetime.now(UTC))
            if key is None:
                print(f"{args.commit[:7]} never passed a deploy's checks, so it isn't recorded.")
            else:
                print(f"Recorded {args.commit[:7]} again, as the newest that passed: {key}")
        elif args.command == "record":
            key = record(s3, args.bucket, args.commit, datetime.now(UTC))
            print(f"Recorded that {args.commit[:7]} passed on staging: {key}")
        else:
            print(target(s3, args.bucket, args.api, args.ref, args.failed))
    except RollbackError as error:
        print(error, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
