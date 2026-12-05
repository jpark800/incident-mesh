from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from incimesh.app.composition import Runtime, build
from incimesh.app.config import Config
from incimesh.core.approvals import silence_hash
from incimesh.core.models import Actor, AlertAction, Approval, Incident, Principal
from incimesh.core.scenario import load_scenario

ROOT = Path(__file__).resolve().parent.parent
NOW = datetime(2026, 11, 24, 14, 5, tzinfo=UTC)
ANA = Actor(type="human", id="ana")


@pytest.fixture
def runtime(tmp_path: Path) -> Runtime:
    config = Config(
        sources_file=ROOT / "config/local/sources.yaml", data_dir=tmp_path, investigation_workers=0
    )
    return build(config, clock=lambda: NOW)


def fire_bad_deploy(runtime: Runtime) -> Incident:
    scenario = load_scenario(ROOT / "scenarios/bad-deploy-checkout.yaml")
    incident = None
    for alert in scenario.alerts:
        sim = runtime.simulated(alert.source)
        for event in sim.to_events(sim.fire(alert, scenario.service, NOW)):
            incident = runtime.lifecycle.receive(event)
    assert incident is not None
    return incident


def results(runtime: Runtime, incident_id: str) -> list[tuple[str, str, str]]:
    return [
        (e.data["source"], e.data["action"], e.data["status"])
        for e in runtime.store.events(incident_id)
        if e.type == "alert_action_result"
    ]


def test_alerts_from_two_sources_group_into_one_incident(runtime: Runtime):
    incident = fire_bad_deploy(runtime)

    assert [a.source for a in incident.alerts] == ["alertmanager", "legacy-monitor"]
    assert len(runtime.store.list_incidents()) == 1
    assert [e.type for e in runtime.store.events(incident.id)].count("page") == 1


def test_each_source_gets_the_right_result(runtime: Runtime):
    incident = fire_bad_deploy(runtime)

    runtime.lifecycle.acknowledge(incident.id, ANA)
    runtime.tick()

    assert results(runtime, incident.id) == [
        ("alertmanager", "acknowledge", "not_supported"),
        ("legacy-monitor", "acknowledge", "applied"),
    ]
    assert runtime.simulated("legacy-monitor").system.alert("chk-checkout-http-5xx")["acknowledged"]
    assert runtime.store.pending_actions() == []


def test_resolving_updates_each_source_and_ignores_the_echo(runtime: Runtime):
    incident = fire_bad_deploy(runtime)

    runtime.lifecycle.resolve(incident.id, ANA)
    runtime.tick()

    assert results(runtime, incident.id) == [
        ("alertmanager", "resolve", "not_supported"),
        ("legacy-monitor", "resolve", "applied"),
    ]
    delivery = [
        e.type
        for e in runtime.store.events(incident.id)
        if e.type in ("alert_action_result", "alert_echo")
    ]
    assert delivery == ["alert_action_result", "alert_echo", "alert_action_result"]
    assert len(runtime.store.list_incidents()) == 1
    stored = runtime.store.get_incident(incident.id)
    assert stored is not None and stored.state == "closed"


def test_out_of_order_and_duplicate_actions_are_handled(runtime: Runtime):
    incident = fire_bad_deploy(runtime)
    runtime.lifecycle.acknowledge(incident.id, ANA)
    runtime.lifecycle.resolve(incident.id, ANA)
    legacy = runtime.simulated("legacy-monitor")
    acknowledge, resolve = [
        a for a in runtime.store.pending_actions() if a.source == legacy.source_id
    ]

    assert legacy.apply(resolve).status == "applied"
    assert legacy.apply(acknowledge).status == "skipped"
    assert legacy.apply(resolve).status == "applied"
    assert legacy.system.applied() == [resolve.action_id]
    state = legacy.system.alert(resolve.source_alert_id)
    assert state["status"] == "resolved" and "acknowledged" not in state

    runtime.tick()
    assert [r for r in results(runtime, incident.id) if r[0] == "legacy-monitor"] == [
        ("legacy-monitor", "acknowledge", "skipped"),
        ("legacy-monitor", "resolve", "applied"),
    ]


def test_a_silence_needs_a_matching_unused_approval(runtime: Runtime):
    incident = fire_bad_deploy(runtime)
    sim = runtime.simulated("alertmanager")
    ref = incident.alerts[0]
    until = NOW + timedelta(hours=1)

    def silence(action_id: str, sequence: int, approval_id: str) -> AlertAction:
        return AlertAction(
            action_id=action_id,
            sequence=sequence,
            incident_id=incident.id,
            source=ref.source,
            source_alert_id=ref.source_alert_id,
            action="silence",
            silence_until=until,
            actor=ANA,
            cause_event_id="evt-1",
            approval_id=approval_id,
        )

    runtime.store.add_approval(
        Approval(
            id="apr-1",
            incident_id=incident.id,
            action_name="silence",
            params_hash=silence_hash(ref.source, ref.source_alert_id, until),
            approver=Principal(type="human", id="ana"),
            policy_id="default",
            policy_version=1,
            created_at=NOW,
            expires_at=NOW + timedelta(minutes=30),
        )
    )

    assert sim.apply(silence("act-1", 1, "apr-made-up")).status == "failed"
    assert sim.apply(silence("act-2", 2, "apr-1")).status == "applied"
    assert sim.apply(silence("act-3", 3, "apr-1")).status == "failed"
    assert sim.system.alert(ref.source_alert_id)["silenced_until"] == until.isoformat()


def test_an_unknown_scenario_source_is_reported(runtime: Runtime):
    with pytest.raises(KeyError, match="no source"):
        runtime.sim_for("datadog-prod")
