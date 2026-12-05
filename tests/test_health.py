"""The health page's report (#146), read from the event log of recent incidents."""

from dataclasses import replace
from pathlib import Path
from typing import Any, cast

from fastapi.testclient import TestClient

from incimesh.app.composition import Runtime
from incimesh.app.health import Check, health_report
from incimesh.app.main import create_app
from incimesh.core.models import SYSTEM, Actor
from tests.helpers import Clock, current, fire, local_runtime, settle

AGENT = Actor(type="agent", id="investigator")


def checks(runtime: Runtime) -> dict[str, Check]:
    return {check.name: check for check in health_report(runtime).checks}


def test_with_nothing_yet_every_check_is_idle_but_the_demo(tmp_path: Path):
    found = checks(local_runtime(tmp_path))

    assert {name: check.status for name, check in found.items()} == {
        "Demo environment": "ok",
        "Intake": "idle",
        "alertmanager": "idle",
        "legacy-monitor": "idle",
        "Agent": "idle",
        "Slack": "idle",
        "Dead-letter queues": "idle",
    }


def test_a_scenario_shows_intake_its_sources_and_the_agent_working(tmp_path: Path):
    runtime = local_runtime(tmp_path)
    incident = fire(runtime, "bad-deploy-checkout")
    settle(runtime)
    assert current(runtime, incident.id).investigation_status == "awaiting_decision"

    found = checks(runtime)

    assert found["Intake"].status == "ok"
    assert found["Intake"].incidents == (incident.id,)
    assert found["alertmanager"].status == "ok"
    assert found["alertmanager"].detail.startswith("1 alert from it.")
    assert found["Agent"].status == "ok"
    assert found["Agent"].detail == "The latest investigation finished."


def test_a_failed_status_update_needs_attention(tmp_path: Path):
    runtime = local_runtime(tmp_path)
    incident = fire(runtime, "bad-deploy-checkout")
    runtime.lifecycle.record(
        incident.id,
        "alert_action_result",
        SYSTEM,
        {"action": "acknowledge", "source": "alertmanager", "status": "failed", "detail": "503"},
    )

    found = checks(runtime)["alertmanager"]

    assert found.status == "attention"
    assert found.detail == "Its latest status update failed (acknowledge: failed). 503"
    assert found.incidents == (incident.id,)


def test_a_stuck_investigation_needs_attention(tmp_path: Path):
    clock = Clock()
    runtime = local_runtime(tmp_path, clock=clock)
    incident = fire(runtime, "bad-deploy-checkout")
    runtime.lifecycle.record(
        incident.id, "investigation_started", AGENT, investigation_status="running"
    )
    assert checks(runtime)["Agent"].detail == "1 investigation running."

    clock.advance(15)

    found = checks(runtime)["Agent"]
    assert found.status == "attention"
    assert found.incidents == (incident.id,)


def test_a_failed_investigation_needs_attention(tmp_path: Path):
    runtime = local_runtime(tmp_path)
    incident = fire(runtime, "bad-deploy-checkout")
    runtime.lifecycle.record(
        incident.id,
        "investigation_failed",
        SYSTEM,
        {"error": "TimeoutError()"},
        investigation_status="failed",
    )

    found = checks(runtime)["Agent"]

    assert found.status == "attention"
    assert found.detail == "The latest investigation failed. TimeoutError()"


def test_an_incident_without_its_slack_message_needs_attention(tmp_path: Path):
    clock = Clock()
    runtime = replace(local_runtime(tmp_path, clock=clock), slack=cast(Any, object()))
    incident = fire(runtime, "bad-deploy-checkout")
    assert checks(runtime)["Slack"].status == "ok"  # still within the grace

    clock.advance(2)

    found = checks(runtime)["Slack"]
    assert found.status == "attention"
    assert found.incidents == (incident.id,)


class Queues:
    def __init__(self, depths: dict[str, int] | Exception):
        self.found = depths

    def depths(self) -> dict[str, int]:
        if isinstance(self.found, Exception):
            raise self.found
        return self.found


def test_a_message_in_a_dead_letter_queue_needs_attention(tmp_path: Path):
    runtime = local_runtime(tmp_path)
    empty = replace(runtime, dead_letters=Queues({"incimesh-jobs-dead.fifo": 0, "b": 0}))
    full = replace(runtime, dead_letters=Queues({"incimesh-jobs-dead.fifo": 2, "b": 0}))
    broken = replace(runtime, dead_letters=Queues(PermissionError("denied")))

    assert checks(empty)["Dead-letter queues"].detail == "All 2 are empty."
    assert checks(full)["Dead-letter queues"].status == "attention"
    assert checks(full)["Dead-letter queues"].detail.startswith(
        "incimesh-jobs-dead.fifo holds 2 messages."
    )
    assert checks(broken)["Dead-letter queues"].status == "attention"


def test_the_report_is_public(tmp_path: Path):
    client = TestClient(create_app(local_runtime(tmp_path), background=False))

    response = client.get("/api/health/details")

    assert response.status_code == 200
    assert [check["kind"] for check in response.json()["checks"]][:2] == ["demo", "intake"]
