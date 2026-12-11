import subprocess
from pathlib import Path

import pytest

from incimesh.deploy import release
from incimesh.deploy.release import (
    Deployment,
    Refused,
    bumped,
    check_bump,
    latest,
    main,
    plan,
    pull_requests,
)


def git(*args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=Test", "-c", "user.email=test@example.com", *args],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def merge(number: int) -> str:
    """Merge pull request `number`, one commit on its own branch, into the current branch."""
    current = git("branch", "--show-current")
    git("switch", "--quiet", "-c", f"pr-{number}")
    Path(f"change-{number}").write_text(str(number))
    git("add", f"change-{number}")
    git("commit", "--quiet", "-m", f"Change {number}")
    git("switch", "--quiet", current)
    git(
        "merge",
        "--quiet",
        "--no-ff",
        "-m",
        f"Merge pull request #{number} from owner/pr-{number}",
        f"pr-{number}",
    )
    return git("rev-parse", "HEAD")


@pytest.fixture(autouse=True)
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """A repository on `main` with a first commit; each test runs inside it, away from GitHub."""

    def offline(path: str) -> None:
        raise AssertionError(f"a test called GitHub: {path}")

    monkeypatch.setattr(release, "gh", offline)
    monkeypatch.chdir(tmp_path)
    git("init", "--quiet", "--initial-branch", "main")
    Path("one").write_text("one")
    git("add", "one")
    git("commit", "--quiet", "-m", "One")


def succeeded(*commits: str) -> list[Deployment]:
    return [Deployment(commit, "success") for commit in commits]


def labeled(labels: dict[int, set[str]]):
    return lambda number: labels.get(number, set())


def test_versions_bump_from_the_highest_tag():
    assert latest(["v0.9.1", "v0.10.0", "v0.2.0", "notes", "v1.0"]) == "v0.10.0"
    assert latest(["notes"]) is None
    assert bumped(None, "major") == "v0.1.0"
    assert bumped("v0.3.1", "patch") == "v0.3.2"
    assert bumped("v0.3.1", "minor") == "v0.4.0"
    assert bumped("v0.3.1", "major") == "v1.0.0"


def test_merge_subjects_name_the_pull_requests():
    subjects = [
        "Merge pull request #12 from owner/fix",
        "Merge remote-tracking branch 'origin/main' into fix",
        "Merge pull request #3 from owner/feature",
    ]

    assert pull_requests(subjects) == [3, 12]


def test_labels_limit_the_bump():
    with pytest.raises(Refused, match="Pull request #4 is labeled feature, so patch isn't allowed"):
        check_bump("patch", {3: {"fix"}, 4: {"feature"}})
    check_bump("minor", {4: {"feature"}})
    with pytest.raises(Refused, match="Pull requests #4, #5 are labeled breaking, so only major"):
        check_bump("minor", {4: {"breaking"}, 5: {"breaking", "feature"}})
    check_bump("major", {4: {"breaking"}})


def test_the_first_release_is_v0_1_0_on_the_last_successful_deployment():
    merge(1)
    head = merge(2)

    found = plan("major", "main", listing=lambda: succeeded(head))

    assert (found.version, found.commit, found.previous) == ("v0.1.0", head, None)
    assert found.pull_requests == [1, 2]
    assert not found.hotfix
    assert found.notes == ["The first release is v0.1.0, whatever the bump."]


def test_a_release_bumps_the_previous_one_and_checks_the_labels_since():
    merge(1)
    git("tag", "v0.1.0")
    merge(2)
    head = merge(3)
    labels = labeled({1: {"breaking"}, 3: {"feature"}})

    with pytest.raises(Refused, match="#3 is labeled feature"):
        plan("patch", "main", listing=lambda: succeeded(head), labeled=labels)
    found = plan("minor", "main", listing=lambda: succeeded(head), labeled=labels)

    assert (found.version, found.previous, found.pull_requests) == ("v0.2.0", "v0.1.0", [2, 3])
    assert found.notes == []


def test_it_tags_the_last_deployment_that_succeeded_and_says_what_came_after():
    good = merge(1)
    bad = merge(2)
    deployments = [Deployment(bad, "failure"), Deployment(good, "success")]

    found = plan("patch", "main", listing=lambda: deployments)

    assert found.commit == good
    assert found.notes[0] == (
        f"A newer staging deployment, of {bad[:7]}, is failure; this release tags {good[:7]},"
        " the last that succeeded."
    )


@pytest.mark.parametrize(
    ("bump", "branch", "refusal"),
    [
        ("tiny", "main", "The bump is patch, minor or major, not 'tiny'"),
        ("patch", "feature-x", "Release runs on main or a hotfix/\\* branch, not feature-x"),
        ("minor", "hotfix/v0.1.1", "A hotfix branch releases with patch only, not minor"),
    ],
)
def test_it_refuses_a_bump_or_branch_the_rules_dont_allow(bump: str, branch: str, refusal: str):
    head = merge(1)

    with pytest.raises(Refused, match=refusal):
        plan(bump, branch, listing=lambda: succeeded(head))


def test_it_refuses_without_a_successful_deployment():
    head = merge(1)

    with pytest.raises(Refused, match="No staging deployment has succeeded yet"):
        plan("patch", "main", listing=lambda: [Deployment(head, "failure")])


def test_it_refuses_a_commit_that_is_not_on_the_branch():
    git("switch", "--quiet", "-c", "elsewhere")
    other = merge(1)
    git("switch", "--quiet", "main")

    with pytest.raises(
        Refused, match=f"{other[:7]}, staging's last successful deployment, isn't on main"
    ):
        plan("patch", "main", listing=lambda: succeeded(other))


def test_it_refuses_a_commit_released_already_or_older_than_the_latest_release():
    old = merge(1)
    merge(2)
    git("tag", "v0.1.0")

    with pytest.raises(Refused, match="is already released, as v0.1.0"):
        plan("patch", "main", listing=lambda: succeeded(git("rev-parse", "HEAD")))
    with pytest.raises(Refused, match=f"{old[:7]} doesn't contain v0.1.0, the latest release"):
        plan("patch", "main", listing=lambda: succeeded(old))


def test_a_hotfix_patches_the_release_it_started_from():
    merge(1)
    git("tag", "v0.1.0")
    merge(2)
    git("switch", "--quiet", "-c", "hotfix/v0.1.1", "v0.1.0")
    fixed = merge(3)
    labels = labeled({2: {"feature"}, 3: {"hotfix"}})

    found = plan("patch", "hotfix/v0.1.1", listing=lambda: succeeded(fixed), labeled=labels)

    assert (found.version, found.previous, found.pull_requests) == ("v0.1.1", "v0.1.0", [3])
    assert found.hotfix


def test_a_hotfix_starts_from_the_latest_release_only():
    merge(1)
    git("tag", "v0.1.0")
    merge(2)
    git("tag", "v0.2.0")
    git("switch", "--quiet", "-c", "hotfix/v0.1.1", "v0.1.0")
    fixed = merge(3)

    with pytest.raises(Refused, match="starts from v0.1.0, but the latest release is v0.2.0"):
        plan("patch", "hotfix/v0.1.1", listing=lambda: succeeded(fixed))


def test_main_releases_again_only_once_the_hotfix_is_back():
    merge(1)
    git("tag", "v0.1.0")
    git("switch", "--quiet", "-c", "hotfix/v0.1.1")
    merge(2)
    git("tag", "v0.1.1")
    git("switch", "--quiet", "main")
    ahead = merge(3)

    with pytest.raises(
        Refused, match="doesn't contain v0.1.1, the latest release. If v0.1.1 is a hotfix"
    ):
        plan("minor", "main", listing=lambda: succeeded(ahead))

    git(
        "merge",
        "--quiet",
        "--no-ff",
        "-m",
        "Merge pull request #4 from owner/hotfix/v0.1.1",
        "hotfix/v0.1.1",
    )
    back = git("rev-parse", "HEAD")
    found = plan("minor", "main", listing=lambda: succeeded(back), labeled=labeled({}))

    assert (found.version, found.previous, found.pull_requests) == ("v0.2.0", "v0.1.1", [3, 4])


def test_the_command_writes_the_plan_for_the_workflow(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
):
    head = merge(1)
    output = tmp_path / "output"

    status = main(
        ["plan", "patch", "main", "--output", str(output)], listing=lambda: succeeded(head)
    )

    assert status == 0
    assert output.read_text() == f"version=v0.1.0\ncommit={head}\nprevious=\nhotfix=false\n"
    printed = capsys.readouterr().out
    assert printed.startswith(f"v0.1.0 on {head[:7]}, staging's last successful deployment.\n")
    assert "Previous release: none. Pull requests since: #1." in printed


def test_the_command_says_why_it_refuses(capsys: pytest.CaptureFixture[str]):
    head = merge(1)

    assert main(["plan", "minor", "hotfix/v0.1.1"], listing=lambda: succeeded(head)) == 1
    assert capsys.readouterr().err == "A hotfix branch releases with patch only, not minor.\n"
    assert main(["plan"]) == 2


def test_a_tag_must_be_a_version_to_bump():
    with pytest.raises(ValueError, match="'1.0' isn't a vX.Y.Z tag"):
        bumped("1.0", "patch")


def test_a_hotfix_branch_must_start_from_a_release():
    git("switch", "--quiet", "-c", "hotfix/v0.1.1")
    fixed = merge(1)

    with pytest.raises(Refused, match="hotfix/v0.1.1 doesn't start from a release tag"):
        plan("patch", "hotfix/v0.1.1", listing=lambda: succeeded(fixed))


def test_github_answers_become_deployments_and_labels(monkeypatch: pytest.MonkeyPatch):
    answers = {
        "repos/{owner}/{repo}/deployments?environment=staging&per_page=100": [
            {"id": 2, "sha": "b" * 40},
            {"id": 1, "sha": "a" * 40},
        ],
        "repos/{owner}/{repo}/deployments/2/statuses?per_page=1": [{"state": "failure"}],
        "repos/{owner}/{repo}/deployments/1/statuses?per_page=1": [],
        "repos/{owner}/{repo}/issues/7": {"labels": [{"name": "feature"}, {"name": "docs"}]},
    }
    monkeypatch.setattr(release, "gh", answers.__getitem__)

    assert list(release.deployments()) == [
        Deployment("b" * 40, "failure"),
        Deployment("a" * 40, "none"),
    ]
    assert release.labels(7) == {"feature", "docs"}
