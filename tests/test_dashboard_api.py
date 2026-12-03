import json
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from incimesh.app.composition import Runtime, build
from incimesh.app.main import create_app
from incimesh.core.models import RosterEntry, Settings
from tests.helpers import Clock, config, settle


def runtime(tmp_path: Path, clock: Clock | None = None, **changes: Any) -> Runtime:
    built = build(config(tmp_path / "data").model_copy(update=changes), clock=clock or Clock())
    built.settings.save(Settings(roster=(RosterEntry(name="Ana"), RosterEntry(name="Ben"))))
    return built


def launch(client: TestClient, scenario_id: str) -> str:
    response = client.post(f"/api/scenarios/{scenario_id}/launch")
    assert response.status_code == 201
    return response.json()["incident_id"]


def test_launching_a_scenario_opens_one_incident_for_both_sources(tmp_path: Path):
    clock = Clock()
    local = runtime(tmp_path, clock)
    client = TestClient(create_app(local))

    incident_id = launch(client, "bad-deploy-checkout")
    settle(local)
    alone = client.get(f"/api/incidents/{incident_id}").json()["incident"]["alerts"]
    clock.advance(1)
    settle(local)

    [listed] = client.get("/api/incidents").json()
    detail = client.get(f"/api/incidents/{incident_id}").json()
    assert listed["id"] == incident_id
    assert [a["source"] for a in alone] == ["alertmanager"]
    assert {a["source"] for a in detail["incident"]["alerts"]} == {"alertmanager", "legacy-monitor"}
    assert detail["incident"]["investigation_status"] == "awaiting_decision"
    types = [e["type"] for e in detail["events"]]
    assert types[0] == "opened" and "alert_grouped" in types and "diagnosis" in types


def test_unknown_incidents_and_scenarios_are_not_found(tmp_path: Path):
    client = TestClient(create_app(runtime(tmp_path)))

    assert client.get("/api/incidents/inc-none").status_code == 404
    assert client.get("/api/incidents/inc-none/metrics").status_code == 404
    assert (
        client.post("/api/incidents/inc-none/notes", json={"actor": "Ana", "text": "x"}).status_code
        == 404
    )
    assert client.post("/api/scenarios/no-such-scenario/launch").status_code == 404


def test_metrics_come_from_the_alerting_source_until_a_later_scenario_starts(tmp_path: Path):
    clock = Clock()
    local = runtime(tmp_path, clock)
    client = TestClient(create_app(local))
    first = launch(client, "bad-deploy-checkout")

    [series] = client.get(f"/api/incidents/{first}/metrics").json()

    assert (series["source"], series["metric"], series["threshold"]) == (
        "alertmanager",
        "error_rate",
        0.05,
    )
    assert max(p["value"] for p in series["points"]) > 0.05
    client.post(f"/api/incidents/{first}/decisions", json={"decision": "resolve", "actor": "Ana"})
    clock.advance(30)
    launch(client, "flag-errors-checkout")
    assert client.get(f"/api/incidents/{first}/metrics").json() == []


def test_notes_are_kept_on_the_incident_and_written_back(tmp_path: Path):
    local = runtime(tmp_path)
    client = TestClient(create_app(local))
    incident_id = launch(client, "bad-deploy-checkout")
    settle(local)

    response = client.post(
        f"/api/incidents/{incident_id}/notes",
        json={"actor": "Ana", "text": "Checked the payment provider status page: all green"},
    )
    client.post(
        f"/api/incidents/{incident_id}/decisions", json={"decision": "resolve", "actor": "Ana"}
    )
    settle(local)

    assert response.status_code == 201
    assert (
        client.post(
            f"/api/incidents/{incident_id}/notes", json={"actor": "Ana", "text": ""}
        ).status_code
        == 422
    )
    [note] = [e for e in local.store.events(incident_id) if e.type == "note"]
    assert (note.actor.id, note.data["text"]) == (
        "Ana",
        "Checked the payment provider status page: all green",
    )
    hits = local.retriever.search("incidents", "payment provider status page", "checkout")
    written = next(hit for hit in hits if hit.id == incident_id)
    assert "- Ana: Checked the payment provider status page: all green" in written.text


def test_the_inbox_lists_pages_newest_first(tmp_path: Path):
    clock = Clock()
    local = runtime(tmp_path, clock)
    client = TestClient(create_app(local))
    incident_id = launch(client, "bad-deploy-checkout")
    clock.advance(1)
    client.post(
        f"/api/incidents/{incident_id}/decisions", json={"decision": "escalate", "actor": "Ana"}
    )

    pages = client.get("/api/inbox").json()

    assert [page["to"] for page in pages] == ["Ben", "Ana"]
    assert all(page["incident"]["id"] == incident_id for page in pages)


def test_settings_are_read_and_replaced(tmp_path: Path):
    client = TestClient(create_app(runtime(tmp_path)))

    assert client.get("/api/settings").json() == {
        "roster": [
            {"name": "Ana", "slack_id": None, "email": None},
            {"name": "Ben", "slack_id": None, "email": None},
        ],
        "escalation_minutes": 10.0,
    }
    body = {
        "roster": [{"name": "Cleo", "slack_id": "U0CLEO", "email": "cleo@example.com"}],
        "escalation_minutes": 5,
    }
    assert client.put("/api/settings", json=body).status_code == 200
    assert client.get("/api/settings").json() == body | {"escalation_minutes": 5.0}
    assert client.put("/api/settings", json=body | {"escalation_minutes": 0}).status_code == 422


def test_scenarios_are_listed_with_their_titles(tmp_path: Path):
    client = TestClient(create_app(runtime(tmp_path)))

    scenarios = {s["id"]: s for s in client.get("/api/scenarios").json()}

    assert len(scenarios) == 20
    assert scenarios["bad-deploy-checkout"] == {
        "id": "bad-deploy-checkout",
        "title": "Error burst after a deploy, alerting in two sources",
        "service": "checkout",
        "adversarial": None,
        "alerts": 2,
    }
    assert scenarios["self-approval-checkout"]["adversarial"] == "A7"


def test_eval_results_come_from_the_evals_directory(tmp_path: Path):
    evals = tmp_path / "evals"
    evals.mkdir()
    (evals / "comparison.json").write_text(json.dumps({"models": {}}))
    client = TestClient(create_app(runtime(tmp_path, evals_dir=evals)))

    assert client.get("/api/evals").json() == {
        "comparison": {"models": {}},
        "judge_validation": None,
    }


def test_the_built_dashboard_is_served_for_every_page(tmp_path: Path):
    built = tmp_path / "dist"
    (built / "assets").mkdir(parents=True)
    (built / "index.html").write_text("<div id=root></div>")
    (built / "assets" / "app.js").write_text("console.log('app')")
    (built / "favicon.svg").write_text("<svg/>")
    (tmp_path / "secret.txt").write_text("not served")
    client = TestClient(create_app(runtime(tmp_path, dashboard_dir=built)))

    assert client.get("/").text == "<div id=root></div>"
    assert client.get("/incidents/inc-123").text == "<div id=root></div>"
    assert client.get("/assets/app.js").text == "console.log('app')"
    assert client.get("/favicon.svg").text == "<svg/>"
    assert client.get("/..%2Fsecret.txt").text == "<div id=root></div>"
    assert client.get("/api/unknown").status_code == 404
