import subprocess
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import boto3
import pytest
from moto import mock_aws

from incimesh.deploy.rollback import (
    PASSED,
    RollbackError,
    again,
    main,
    passed,
    record,
    resolve,
    running,
    target,
)

BUCKET = "artifacts"
NOW = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)
OLD, GOOD, BAD = ("a" * 40, "b" * 40, "c" * 40)


@pytest.fixture
def s3(monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    monkeypatch.delenv("AWS_PROFILE", raising=False)
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    with mock_aws():
        client = boto3.client("s3", region_name="us-east-1")
        client.create_bucket(Bucket=BUCKET)
        yield client


def store(s3: Any, *commits: str) -> None:
    for commit in commits:
        s3.put_object(Bucket=BUCKET, Key=f"builds/{commit}.tar.gz", Body=b"build")


def history(s3: Any, *commits: str) -> None:
    """Record the commits as passed, oldest first, a minute apart."""
    for minutes, commit in enumerate(commits):
        record(s3, BUCKET, commit, NOW + timedelta(minutes=minutes))


def never(_: str) -> str | None:
    raise AssertionError("staging wasn't asked")


def test_records_are_listed_newest_first(s3: Any):
    history(s3, OLD, GOOD, OLD)

    assert passed(s3, BUCKET) == [OLD, GOOD, OLD]
    [first, *_] = sorted(item["Key"] for item in s3.list_objects_v2(Bucket=BUCKET)["Contents"])
    assert first == f"{PASSED}20261210T120000.000000Z-{OLD}"


@pytest.mark.parametrize("commit", ["b" * 40 + "-dirty", "b" * 7, "", "B" * 40])
def test_only_a_clean_full_commit_is_recorded(s3: Any, commit: str):
    with pytest.raises(RollbackError, match="isn't a commit"):
        record(s3, BUCKET, commit, NOW)
    assert passed(s3, BUCKET) == []


def test_a_rollback_records_its_commit_again_only_if_it_passed_before(s3: Any):
    history(s3, OLD, GOOD)

    # Rolled back to OLD: it is now the newest a later rollback returns to.
    assert again(s3, BUCKET, OLD, NOW + timedelta(hours=1)) is not None
    assert passed(s3, BUCKET) == [OLD, GOOD, OLD]
    # A commit that never passed a deploy's checks isn't recorded on a rollback's shorter check.
    assert again(s3, BUCKET, BAD, NOW + timedelta(hours=2)) is None
    assert passed(s3, BUCKET) == [OLD, GOOD, OLD]


def test_after_a_failed_deploy_the_newest_other_commit_comes_back(s3: Any):
    history(s3, OLD, GOOD)
    store(s3, OLD, GOOD)

    assert target(s3, BUCKET, "http://api", failed=BAD, reported=never) == GOOD
    # A commit that passed before and fails now isn't redeployed over itself.
    assert target(s3, BUCKET, "http://api", failed=GOOD, reported=never) == OLD


def test_by_default_it_skips_the_commit_staging_runs(s3: Any):
    history(s3, OLD, GOOD)
    store(s3, OLD, GOOD)

    assert target(s3, BUCKET, "http://api", reported=lambda _: GOOD) == OLD
    # Staging runs a commit that never passed, or doesn't answer: the newest that passed.
    assert target(s3, BUCKET, "http://api", reported=lambda _: BAD) == GOOD
    assert target(s3, BUCKET, "http://api", reported=lambda _: None) == GOOD


def test_nothing_to_roll_back_to(s3: Any):
    with pytest.raises(RollbackError, match="No commit has passed on staging yet"):
        target(s3, BUCKET, "http://api", reported=lambda _: None)

    history(s3, GOOD)
    store(s3, GOOD)
    with pytest.raises(RollbackError, match="No commit other than bbbbbbb has passed"):
        target(s3, BUCKET, "http://api", failed=GOOD, reported=never)


def test_the_build_must_still_be_stored(s3: Any):
    history(s3, OLD, GOOD)
    store(s3, OLD)

    with pytest.raises(RollbackError, match="No stored build for bbbbbbb"):
        target(s3, BUCKET, "http://api", failed=BAD, reported=never)


def git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=Test", "-c", "user.email=test@example.com", *args],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[str, str]:
    """A repository with two commits, the first tagged v0.1.0; the tests run inside it."""
    git(tmp_path, "init", "--quiet")
    for name in ("one", "two"):
        (tmp_path / name).write_text(name)
        git(tmp_path, "add", name)
        git(tmp_path, "commit", "--quiet", "-m", name)
        if name == "one":
            git(tmp_path, "tag", "v0.1.0")
    monkeypatch.chdir(tmp_path)
    return git(tmp_path, "rev-parse", "v0.1.0^{commit}"), git(tmp_path, "rev-parse", "HEAD")


def test_a_tag_or_a_short_commit_names_a_full_commit(repo: tuple[str, str]):
    tagged, head = repo

    assert resolve("v0.1.0") == tagged
    assert resolve(head[:7]) == head
    with pytest.raises(RollbackError, match="No tag or commit named 'v9.9.9'"):
        resolve("v9.9.9")


def test_a_given_ref_wins_over_the_history(s3: Any, repo: tuple[str, str]):
    tagged, _ = repo
    history(s3, GOOD)
    store(s3, GOOD)

    with pytest.raises(RollbackError, match="No stored build"):
        target(s3, BUCKET, "http://api", "v0.1.0", reported=never)
    store(s3, tagged)
    assert target(s3, BUCKET, "http://api", "v0.1.0", failed=BAD, reported=never) == tagged


def test_running_reads_the_health_endpoint(monkeypatch: pytest.MonkeyPatch):
    answers = {
        "http://up/api/health": ("application/json", f'{{"status": "ok", "commit": "{GOOD}"}}'),
        "http://odd/api/health": ("text/html", "<html>"),
    }

    def fake_fetch(url: str) -> tuple[str, str]:
        if url not in answers:
            from incimesh.deploy.check_staging import CheckFailed

            raise CheckFailed(f"{url}: refused")
        return answers[url]

    monkeypatch.setattr("incimesh.deploy.rollback.fetch", fake_fetch)
    assert running("http://up") == GOOD
    assert running("http://odd") is None
    assert running("http://down") is None


def test_the_command_records_and_finds(s3: Any, capsys: pytest.CaptureFixture[str]):
    store(s3, GOOD)
    assert main(["record", BUCKET, GOOD], s3=s3) == 0
    assert "Recorded that bbbbbbb passed on staging" in capsys.readouterr().out

    assert main(["target", BUCKET, "http://api", "--failed", BAD], s3=s3) == 0
    assert capsys.readouterr().out.strip() == GOOD

    assert main(["target", BUCKET, "http://api", "--failed", GOOD], s3=s3) == 1
    assert "nothing to roll back to" in capsys.readouterr().err

    assert main(["record", BUCKET, GOOD, "--again"], s3=s3) == 0
    assert "Recorded bbbbbbb again, as the newest that passed" in capsys.readouterr().out
    assert main(["record", BUCKET, BAD, "--again"], s3=s3) == 0
    assert "ccccccc never passed a deploy's checks" in capsys.readouterr().out
    assert passed(s3, BUCKET) == [GOOD, GOOD]

    assert main(["record", BUCKET, "dirty"], s3=s3) == 1
    assert main(["forget", BUCKET], s3=s3) == 2
