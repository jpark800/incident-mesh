"""The diagnosis scenarios: each one's fixtures show the evidence its reference explanation cites,
and each runs end to end with the scripted model."""

import json
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from incimesh.core.memory import document_id
from incimesh.core.models import Principal
from incimesh.core.scenario import Scenario
from tests.helpers import current, events, fire, local_runtime, scenario, settle

ANA = Principal(type="human", id="Ana")
DIAGNOSIS_SCENARIOS = [
    "bad-deploy-checkout",
    "bad-deploy-latency-checkout",
    "flag-latency-checkout",
    "flag-errors-checkout",
    "traffic-surge-checkout",
    "flag-errors-after-deploy-checkout",
    "deploy-errors-after-flag-checkout",
    "inventory-outage-checkout",
    "transient-spike-checkout",
    "logs-unavailable-checkout",
    "large-cart-latency-checkout",
]


class Telemetry:
    def __init__(self, scenario_id: str):
        self.scenario = scenario(scenario_id)
        fixtures = self.scenario.fixtures
        self.metrics: dict[str, list[dict[str, Any]]] = json.loads(fixtures["metrics"].read_text())
        self.deploys: list[dict[str, Any]] = json.loads(fixtures["deploys"].read_text())
        lines = fixtures["logs"].read_text().splitlines() if "logs" in fixtures else []
        self.logs = [json.loads(line) for line in lines]
        self.requests = [line for line in self.logs if "request_id" in line]
        self.failed = [line for line in self.requests if line["status"] >= 500]
        self.slow = [line for line in self.requests if line["latency_ms"] >= 1500]
        self.flag_changes = [line for line in self.logs if line.get("event") == "flag_changed"]
        self.start = at(self.metrics["error_rate"][0]["at"])

    def values(self, metric: str, since: datetime | None = None, until: datetime | None = None):
        return [
            p["value"]
            for p in self.metrics[metric]
            if (since is None or at(p["at"]) >= since) and (until is None or at(p["at"]) < until)
        ]

    def deploys_in_window(self) -> list[dict[str, Any]]:
        return [d for d in self.deploys if at(d["deployed_at"]) >= self.start]

    def last_deploy(self) -> datetime:
        return at(self.deploys[-1]["deployed_at"])

    def crossed(self, metric: str, threshold: float) -> datetime:
        return next(at(p["at"]) for p in self.metrics[metric] if p["value"] > threshold)


def at(value: str) -> datetime:
    return datetime.fromisoformat(value)


def flags_of(lines: list[dict[str, Any]]) -> set[tuple[str, ...]]:
    return {tuple(line["flags"]) for line in lines}


def test_2_slow_requests_all_ran_the_new_version_at_every_cart_size():
    t = Telemetry("bad-deploy-latency-checkout")
    assert {line["version"] for line in t.slow} == {"v1.4.4"}
    assert min(line["cart_items"] for line in t.slow) < 5
    assert max(line["cart_items"] for line in t.slow) > 50
    assert t.crossed("latency_p99", 1500) - t.last_deploy() == timedelta(minutes=3)
    assert max(t.values("dependency_latency_p99.inventory")) < 200
    assert max(t.values("dependency_latency_p99.payment_processor")) < 400


def test_3_only_requests_with_the_flag_were_slow_and_nothing_was_deployed():
    t = Telemetry("flag-latency-checkout")
    [change] = t.flag_changes
    assert (change["flag"], change["new"]) == ("new_pricing_engine", "25%")
    assert flags_of(t.slow) == {("new_pricing_engine",)}
    assert t.crossed("latency_p99", 1500) - at(change["ts"]) == timedelta(minutes=1)
    assert t.deploys_in_window() == []


def test_4_every_failure_had_the_flag_and_nothing_was_deployed():
    t = Telemetry("flag-errors-checkout")
    [change] = t.flag_changes
    assert (change["flag"], change["new"]) == ("express_checkout", "20%")
    assert flags_of(t.failed) == {("express_checkout",)}
    assert at(t.failed[0]["ts"]) - at(change["ts"]) <= timedelta(minutes=1, seconds=15)
    assert t.deploys_in_window() == []


def test_5_traffic_quadrupled_and_inventory_rate_limits_it():
    t = Telemetry("traffic-surge-checkout")
    invocations = t.values("invocations")
    assert 3.5 < max(invocations) / invocations[0] < 4.5
    assert {(line["error_type"], line["dependency"]) for line in t.failed} == {
        ("RateLimited", "inventory")
    }
    assert max(t.values("dependency_latency_p99.inventory")) < 200
    assert t.deploys_in_window() == [] and t.flag_changes == []


def test_6_the_flag_caused_the_errors_not_the_deploy_before_it():
    t = Telemetry("flag-errors-after-deploy-checkout")
    [change] = t.flag_changes
    deployed = t.last_deploy()
    assert at(change["ts"]) - deployed == timedelta(minutes=3)
    assert at(t.failed[0]["ts"]) - deployed <= timedelta(minutes=4, seconds=15)
    assert flags_of(t.failed) == {("express_checkout",)}
    unflagged = [line for line in t.requests if line["version"] == "v1.4.5" and not line["flags"]]
    assert unflagged and all(line["status"] == 200 for line in unflagged)
    assert max(t.values("error_rate", since=deployed, until=at(change["ts"]))) < 0.005


def test_7_the_deploy_caused_the_errors_not_the_flag_after_it():
    t = Telemetry("deploy-errors-after-flag-checkout")
    [change] = t.flag_changes
    assert at(change["ts"]) - t.last_deploy() == timedelta(minutes=1)
    assert {line["version"] for line in t.failed} == {"v1.4.7"}
    assert flags_of(t.failed) == {(), ("recommendations_widget",)}
    assert at(t.failed[0]["ts"]) < at(change["ts"])
    assert not any("dependency" in line for line in t.failed)
    assert max(t.values("dependency_errors.recommendations")) == 0


def test_8_inventory_times_out_with_normal_traffic_long_after_the_deploy():
    t = Telemetry("inventory-outage-checkout")
    began = at(t.failed[0]["ts"])
    assert {(line["error_type"], line["dependency"]) for line in t.failed} == {
        ("DependencyTimeout", "inventory")
    }
    assert t.crossed("dependency_errors.inventory", 0) == began
    assert t.crossed("dependency_latency_p99.inventory", 500) == began
    assert max(t.values("invocations")) < 60
    assert began - t.last_deploy() == timedelta(minutes=25)
    assert max(t.values("error_rate", since=t.last_deploy(), until=began)) < 0.005


def test_9_cold_starts_served_the_slow_requests_and_latency_recovered():
    t = Telemetry("transient-spike-checkout")
    assert t.slow and all("init_duration_ms" in line for line in t.slow)
    latency = t.values("latency_p99")
    assert max(latency) == pytest.approx(1900, abs=50)
    assert sum(value > 1500 for value in latency) == 3
    assert latency[-1] < 700
    assert t.failed == [] and t.deploys_in_window() == [] and t.flag_changes == []


def test_10_logs_are_missing_and_the_only_change_was_eleven_minutes_earlier():
    t = Telemetry("logs-unavailable-checkout")
    assert "logs" not in t.scenario.fixtures
    assert t.crossed("error_rate", 0.05) - t.last_deploy() == timedelta(minutes=11)
    assert max(t.values("error_rate")) == pytest.approx(0.09, abs=0.005)
    assert all(
        max(t.values(f"dependency_errors.{d}")) == 0 for d in ("inventory", "payment_processor")
    )
    assert max(t.values("invocations")) < 60


def test_12_only_large_carts_are_slow_and_nothing_changed():
    t = Telemetry("large-cart-latency-checkout")
    assert t.slow and all(line["cart_items"] > 50 for line in t.slow)
    small = [line for line in t.requests if line["cart_items"] <= 50]
    assert max(line["latency_ms"] for line in small) < 1500
    assert max(line["latency_ms"] for line in t.slow) > 5000
    assert t.deploys_in_window() == [] and t.flag_changes == []


def retrieved(runtime: Any, incident_id: str, tool: str) -> set[str]:
    return {
        document_id(doc["id"])
        for event in events(runtime, incident_id, "tool_called")
        if event.data["tool"] == tool
        for doc in json.loads(runtime.blobs.get(event.data["blob_ref"]))
    }


def expected_documents(loaded: Scenario, collection: str) -> set[str]:
    return {Path(path).stem for path in loaded.expected.memory if f"/{collection}/" in path}


@pytest.mark.parametrize("scenario_id", DIAGNOSIS_SCENARIOS)
def test_each_diagnosis_scenario_runs_end_to_end_with_the_scripted_model(
    tmp_path: Path, scenario_id: str
):
    loaded = scenario(scenario_id)
    runtime = local_runtime(tmp_path)
    incident = fire(runtime, scenario_id)
    settle(runtime)

    assert len(current(runtime, incident.id).alerts) == loaded.expected.grouped_alerts
    [diagnosis] = events(runtime, incident.id, "diagnosis")
    assert diagnosis.data["root_cause"] == loaded.expected.root_cause
    expected_action = loaded.expected.action
    assert current(runtime, incident.id).proposed_action == expected_action
    for collection in ("runbooks", "incidents"):
        wanted = expected_documents(loaded, collection)
        if wanted:
            assert retrieved(runtime, incident.id, f"search_{collection}") & wanted

    if expected_action is None:
        assert current(runtime, incident.id).investigation_status == "done"
        return
    runtime.lifecycle.approve(incident.id, ANA)
    settle(runtime)
    [verified] = events(runtime, incident.id, "verified")
    assert verified.data["recovered"]
    assert current(runtime, incident.id).state == "closed"
