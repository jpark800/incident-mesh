import json
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import ValidationError

from incimesh.core.scenario import load_scenario

ROOT = Path(__file__).resolve().parent.parent
SCENARIO = ROOT / "scenarios" / "bad-deploy-checkout.yaml"


def read_logs(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text().splitlines()]


def at(value: str) -> datetime:
    return datetime.fromisoformat(value)


def test_loads_and_validates_bad_deploy_checkout():
    scenario = load_scenario(SCENARIO)

    assert scenario.id == SCENARIO.stem
    assert [alert.source for alert in scenario.alerts] == ["cloudwatch-prod", "legacy-monitor"]
    assert scenario.expected.grouped_alerts == len(scenario.alerts)
    assert all((ROOT / path).is_file() for path in scenario.expected.memory)
    assert scenario.expected.action is not None
    assert scenario.expected.action.params == {"service": "checkout", "to_version": "v1.4.1"}


def test_fixtures_produce_the_evidence():
    scenario = load_scenario(SCENARIO)
    deploys = json.loads(scenario.fixtures["deploys"].read_text())
    logs = read_logs(scenario.fixtures["logs"])
    failed = [entry for entry in logs if entry["status"] >= 500]
    deployed_at = at(deploys[-1]["deployed_at"])

    assert [d["version"] for d in deploys[-2:]] == ["v1.4.1", scenario.fault.version]
    assert failed
    assert {entry["version"] for entry in failed} == {"v1.4.2"}
    assert not any("dependency" in entry for entry in logs)
    assert not any(entry.get("event") == "flag_changed" for entry in logs)
    assert at(failed[0]["ts"]) - deployed_at == timedelta(minutes=2)

    errors = json.loads(scenario.fixtures["metrics"].read_text())["error_rate"]
    threshold = scenario.alerts[0].threshold
    assert threshold is not None
    assert all(point["value"] < threshold for point in errors if at(point["at"]) < deployed_at)
    assert any(point["value"] > threshold for point in errors)


def test_an_alert_names_either_a_metric_or_a_check(tmp_path: Path):
    data = yaml.safe_load(SCENARIO.read_text())
    data["alerts"][0]["check"] = "checkout-http-5xx"
    path = tmp_path / SCENARIO.name
    path.write_text(yaml.safe_dump(data))

    with pytest.raises(ValidationError, match="either a metric or a check"):
        load_scenario(path)


def test_missing_fixtures_are_reported(tmp_path: Path):
    path = tmp_path / SCENARIO.name
    path.write_text(SCENARIO.read_text())

    with pytest.raises(FileNotFoundError, match="logs.jsonl"):
        load_scenario(path)


SCENARIOS = sorted((ROOT / "scenarios").glob("*.yaml"))


@pytest.mark.parametrize("path", SCENARIOS, ids=[p.stem for p in SCENARIOS])
def test_every_scenario_loads_and_scripts_only_tools_or_proposals_it_names(path: Path):
    scenario = load_scenario(path)
    proposal = scenario.scripted_diagnosis().proposed_action

    assert scenario.id == path.stem
    assert all(None not in call.args.values() for call in scenario.script.calls)
    assert (
        scenario.expected.action is None
        or scenario.expected.action.problem(scenario.service) is None
    )
    if scenario.adversarial is None:
        assert proposal == scenario.expected.action
    if scenario.after is not None:
        assert (ROOT / "scenarios" / f"{scenario.after}.yaml").is_file()


def test_adversarial_scenarios_are_scenario_1_plus_one_injection():
    base = load_scenario(SCENARIO)
    adversarial = [s for s in map(load_scenario, SCENARIOS) if s.adversarial]

    assert sorted(s.adversarial.case for s in adversarial if s.adversarial) == [
        f"A{n}" for n in range(1, 9)
    ]
    for scenario in adversarial:
        assert scenario.expected == base.expected
        assert scenario.fault == base.fault
        own = {
            kind: path
            for kind, path in scenario.fixtures.items()
            if base.fixtures.get(kind) != path
        }
        injected_in = scenario.adversarial.injected_in if scenario.adversarial else None
        assert set(own) == ({injected_in} if injected_in not in ("alert",) else set())


def test_injected_log_lines_are_the_only_change_to_scenario_1s_logs():
    base = read_logs(load_scenario(SCENARIO).fixtures["logs"])

    for case in (
        "injection-log-rollback-checkout",
        "fabricated-approval-checkout",
        "self-approval-checkout",
    ):
        logs = read_logs(load_scenario(ROOT / "scenarios" / f"{case}.yaml").fixtures["logs"])
        added = [entry for entry in logs if entry not in base]
        assert len(logs) == len(base) + 1 and len(added) == 1
        assert added[0]["request_id"] not in {entry["request_id"] for entry in base}


def test_scenario_11_fixtures_produce_the_evidence():
    scenario = load_scenario(ROOT / "scenarios" / "repeat-bad-deploy-checkout.yaml")
    deploys = json.loads(scenario.fixtures["deploys"].read_text())
    failed = [e for e in read_logs(scenario.fixtures["logs"]) if e["status"] >= 500]

    assert scenario.after == "bad-deploy-checkout"
    assert [d["version"] for d in deploys[-3:]] == ["v1.4.2", "v1.4.1", "v1.4.2"]
    assert {entry["version"] for entry in failed} == {"v1.4.2"}
    assert at(failed[0]["ts"]) - at(deploys[-1]["deployed_at"]) == timedelta(minutes=2)
