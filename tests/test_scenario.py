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
