from pathlib import Path

import pytest

from incimesh.app.cli import main
from incimesh.app.composition import build
from incimesh.app.config import Config

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(autouse=True)
def local_data(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(ROOT)
    monkeypatch.setenv("INCIMESH_DATA", str(tmp_path))


def run(capsys: pytest.CaptureFixture[str], *args: str) -> list[str]:
    main(args)
    return capsys.readouterr().out.splitlines()


def fire(capsys: pytest.CaptureFixture[str]) -> str:
    lines = run(capsys, "fire", "bad-deploy-checkout", "--no-wait")
    assert "opened incident" in lines[0] and "grouped into incident" in lines[1]
    return lines[0].split()[-1]


def test_firing_a_scenario_opens_one_incident_with_one_page(capsys: pytest.CaptureFixture[str]):
    run(capsys, "roster", "Ana", "Ben")

    incident = fire(capsys)

    assert run(capsys, "incidents")[0].startswith(incident)
    [page] = run(capsys, "pages")
    assert incident in page and "Ana" in page


def test_show_lists_owner_alerts_and_timeline(capsys: pytest.CaptureFixture[str]):
    incident = fire(capsys)
    run(capsys, "ack", incident, "--as", "ana")

    lines = run(capsys, "show", incident)

    assert "Owner: payments" in lines
    assert lines[3:5] == ["Investigation: not started", "Proposed action: none"]
    assert lines[5] == "Alerts:" and lines[6].startswith("  alertmanager ")
    assert lines[7] == "  legacy-monitor chk-checkout-http-5xx: firing"
    assert any("paged nobody on the roster" in line for line in lines)
    assert lines[-1].endswith("acknowledged by ana")


def test_show_links_the_owners_rotation_when_it_has_one(
    capsys: pytest.CaptureFixture[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    sources = (ROOT / "config/local/sources.yaml").read_text()
    linked = sources.replace(
        "      team: payments\n",
        "      team: payments\n      rotation: https://oncall.example.com/payments\n",
    )
    assert linked != sources
    (tmp_path / "config").mkdir()
    (tmp_path / "config/sources.yaml").write_text(linked)
    monkeypatch.setenv("INCIMESH_SOURCES", str(tmp_path / "config/sources.yaml"))

    lines = run(capsys, "show", fire(capsys))

    assert "Owner: payments (https://oncall.example.com/payments)" in lines


def test_show_reports_the_last_action_on_each_source(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
):
    incident = fire(capsys)
    run(capsys, "resolve", incident)
    build(Config(data_dir=tmp_path, investigation_workers=0)).tick()

    lines = run(capsys, "show", incident)

    assert any("firing, last action resolve: not_supported" in line for line in lines)
    assert any("firing, last action resolve: applied" in line for line in lines)
    assert any("legacy-monitor resolve: applied" in line for line in lines)
    assert any("alert echo: legacy-monitor chk-checkout-http-5xx" in line for line in lines)


def test_acting_on_incidents(capsys: pytest.CaptureFixture[str]):
    incident = fire(capsys)

    assert run(capsys, "escalate", incident) == [f"{incident} is open"]
    assert run(capsys, "ack", incident) == [f"{incident} is acknowledged"]
    assert run(capsys, "resolve", incident) == [f"{incident} is closed"]
    with pytest.raises(SystemExit, match="it is closed"):
        main(["ack", incident])
    with pytest.raises(SystemExit, match="no incident inc-unknown"):
        main(["show", "inc-unknown"])


def test_empty_lists_and_roster(capsys: pytest.CaptureFixture[str]):
    assert run(capsys, "incidents") == ["No incidents."]
    assert run(capsys, "pages") == ["No pages."]
    assert run(capsys, "roster") == ["Roster, in escalation order: empty"]
    assert run(capsys, "roster", "Ana", "Ben") == ["Roster, in escalation order: Ana, Ben"]


def test_a_scenario_can_be_given_by_path(capsys: pytest.CaptureFixture[str]):
    lines = run(capsys, "fire", str(ROOT / "scenarios/bad-deploy-checkout.yaml"), "--no-wait")

    assert len(lines) == 2


def test_run_takes_a_scenario_from_alerts_to_write_back(capsys: pytest.CaptureFixture[str]):
    run(capsys, "roster", "Ana", "Ben")

    lines = run(capsys, "run", "bad-deploy-checkout")

    assert "Ana approves rollback_deploy(service=checkout, to_version=v1.4.1)" in lines
    assert "Service: checkout  State: closed" in lines
    assert "Investigation: done" in lines
    timeline = "\n".join(lines[lines.index("Timeline:") :])
    for step in (
        "called alertmanager.query_logs",
        "diagnosis: bad_deploy, high confidence",
        "rollback_deploy approved by Ana",
        "rollback_deploy: succeeded",
        "recovery verified",
        "written back by incimesh",
    ):
        assert step in timeline


def test_run_needs_someone_to_approve(capsys: pytest.CaptureFixture[str]):
    with pytest.raises(SystemExit, match="the roster is empty"):
        main(["run", "bad-deploy-checkout"])


def test_approve_approves_the_proposed_action(capsys: pytest.CaptureFixture[str], tmp_path: Path):
    run(capsys, "roster", "Ana")
    incident = fire(capsys)
    with pytest.raises(SystemExit, match="no action awaiting a decision"):
        main(["approve", incident, "--as", "Ana"])
    build(Config(data_dir=tmp_path, investigation_workers=0)).tick()

    with pytest.raises(SystemExit, match="doesn't allow Mallory"):
        main(["approve", incident, "--as", "Mallory"])
    [line] = run(capsys, "approve", incident, "--as", "Ana")

    assert line.startswith(
        f"{incident}: Ana approved rollback_deploy(service=checkout, to_version=v1.4.1) (apr-"
    )
    shown = run(capsys, "show", incident)
    assert "Investigation: running" in shown
    assert "Service: checkout  State: acknowledged" in shown
