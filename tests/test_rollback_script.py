"""infra/rollback.sh runs make targets in a worktree of an earlier commit, with this checkout's
.env and the commit's stored build, and removes the worktree afterward (#160). `aws` and `make`
are stand-ins that record what they were asked to do."""

import io
import os
import subprocess
import tarfile
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "infra" / "rollback.sh"

FAKE_AWS = """#!/usr/bin/env bash
echo "$*" >> "$FAKES/aws.calls"
cat "$FAKES/build.tar.gz"
"""

FAKE_MAKE = """#!/usr/bin/env bash
{
  echo "dir=$(pwd)"
  echo "head=$(git rev-parse HEAD)"
  echo "env=$(cat .env)"
  echo "build=$(cat dist/lambda.zip 2> /dev/null || echo none)"
  echo "args=$*"
} > "$FAKES/make.calls"
exit "${MAKE_STATUS:-0}"
"""


def git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=Test", "-c", "user.email=test@example.com", *args],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def build_archive() -> bytes:
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w:gz") as archive:
        content = b"the old build"
        member = tarfile.TarInfo("dist/lambda.zip")
        member.size = len(content)
        archive.addfile(member, io.BytesIO(content))
    return data.getvalue()


@pytest.fixture
def setup(tmp_path: Path) -> tuple[Path, str, dict[str, str]]:
    """A repository with an older commit, its .env, and stand-ins for aws and make."""
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init", "--quiet")
    (repo / ".gitignore").write_text(".env\n")
    (repo / "version").write_text("old")
    git(repo, "add", ".")
    git(repo, "commit", "--quiet", "-m", "old")
    old = git(repo, "rev-parse", "HEAD")
    (repo / "version").write_text("new")
    git(repo, "commit", "--quiet", "-am", "new")
    (repo / ".env").write_text("AWS_REGION=us-east-2")

    fakes = tmp_path / "fakes"
    (fakes / "bin").mkdir(parents=True)
    for name, body in (("aws", FAKE_AWS), ("make", FAKE_MAKE)):
        (fakes / "bin" / name).write_text(body)
        (fakes / "bin" / name).chmod(0o755)
    (fakes / "build.tar.gz").write_bytes(build_archive())
    temp = tmp_path / "temp"
    temp.mkdir()
    env = {
        **os.environ,
        "PATH": f"{fakes / 'bin'}:{os.environ['PATH']}",
        "FAKES": str(fakes),
        "TMPDIR": str(temp),
        "ARTIFACTS_BUCKET": "artifacts",
    }
    return repo, old, env


def run(repo: Path, env: dict[str, str], *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(SCRIPT), *args], cwd=repo, env=env, capture_output=True, text=True, check=False
    )


def calls(env: dict[str, str], name: str) -> str:
    path = Path(env["FAKES"]) / f"{name}.calls"
    return path.read_text() if path.exists() else ""


def test_runs_the_targets_on_the_commit_with_its_build(setup: tuple[Path, str, dict[str, str]]):
    repo, old, env = setup

    result = run(repo, env, old, "deploy", "check-staging")

    assert result.returncode == 0, result.stderr
    made = dict(line.split("=", 1) for line in calls(env, "make").splitlines())
    assert made["head"] == old
    assert made["dir"] != str(repo)
    assert made["env"] == "AWS_REGION=us-east-2"
    assert made["build"] == "the old build"
    cache = repo / "infra" / "terraform" / ".plugin-cache"
    assert made["args"] == f"COMMIT={old} TF_PLUGIN_CACHE_DIR={cache} deploy check-staging"
    assert f"s3://artifacts/builds/{old}.tar.gz" in calls(env, "aws")
    # The worktree is gone, and this checkout is as it was.
    assert git(repo, "worktree", "list").count("\n") == 0
    assert list(Path(env["TMPDIR"]).iterdir()) == []
    assert (repo / "version").read_text() == "new"


def test_a_plan_needs_no_build(setup: tuple[Path, str, dict[str, str]]):
    repo, old, env = setup

    result = run(repo, env, old, "plan-check", "DESTRUCTIVE_FILE=/tmp/found")

    assert result.returncode == 0, result.stderr
    assert calls(env, "aws") == ""
    assert "build=none" in calls(env, "make")
    assert f"COMMIT={old} " in calls(env, "make")


def test_a_failing_target_fails_and_still_cleans_up(setup: tuple[Path, str, dict[str, str]]):
    repo, old, env = setup

    result = run(repo, env | {"MAKE_STATUS": "3"}, old, "deploy")

    assert result.returncode == 3
    assert git(repo, "worktree", "list").count("\n") == 0
    assert list(Path(env["TMPDIR"]).iterdir()) == []


def test_needs_a_commit_and_a_target(setup: tuple[Path, str, dict[str, str]]):
    repo, old, env = setup

    assert run(repo, env, old).returncode == 2
    assert run(repo, env, "f" * 40, "deploy").returncode != 0
    assert calls(env, "make") == ""
    assert list(Path(env["TMPDIR"]).iterdir()) == []
