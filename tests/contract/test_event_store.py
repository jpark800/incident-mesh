from datetime import UTC, datetime, timedelta

import pytest

from incimesh.core.models import (
    Actor,
    AlertAction,
    AlertEvent,
    AlertRef,
    Approval,
    Incident,
    IncidentEvent,
    Principal,
)
from incimesh.core.ports import ConflictError, EventStore

NOW = datetime(2026, 11, 24, 14, 5, tzinfo=UTC)
SYSTEM = Actor(type="system", id="incimesh")


def incident(incident_id: str = "inc-1", service: str = "checkout", **changes: object) -> Incident:
    fields: dict[str, object] = {
        "id": incident_id,
        "service": service,
        "alert_type": "error_rate",
        "title": "checkout error_rate above 0.05",
        "alerts": (AlertRef(source="legacy-monitor", source_alert_id="chk-1", status="firing"),),
        "opened_at": NOW,
    }
    return Incident.model_validate(fields | changes)


def event(event_id: str, incident_id: str = "inc-1") -> IncidentEvent:
    return IncidentEvent(id=event_id, incident_id=incident_id, type="note", at=NOW, actor=SYSTEM)


def ack(action_id: str, sequence: int = 1) -> AlertAction:
    return AlertAction(
        action_id=action_id,
        sequence=sequence,
        incident_id="inc-1",
        source="legacy-monitor",
        source_alert_id="chk-1",
        action="acknowledge",
        actor=Actor(type="human", id="user-1"),
        cause_event_id="evt-1",
    )


def test_get_returns_the_created_incident(event_store: EventStore):
    event_store.create_incident(incident(), [event("evt-1")])

    assert event_store.get_incident("inc-1") == incident()
    assert event_store.get_incident("inc-2") is None
    assert [e.id for e in event_store.events("inc-1")] == ["evt-1"]


def test_update_saves_events_and_actions_and_bumps_the_version(event_store: EventStore):
    event_store.create_incident(incident(), [])

    saved = event_store.update_incident(
        incident(state="acknowledged"), [event("evt-2")], [ack("act-1")]
    )

    assert saved.version == 2
    assert event_store.get_incident("inc-1") == saved
    assert [e.id for e in event_store.events("inc-1")] == ["evt-2"]
    assert [a.action_id for a in event_store.pending_actions()] == ["act-1"]


def test_a_stale_update_saves_nothing(event_store: EventStore):
    event_store.create_incident(incident(), [])
    read_twice = event_store.get_incident("inc-1")
    assert read_twice is not None
    event_store.update_incident(read_twice.model_copy(update={"state": "acknowledged"}))

    with pytest.raises(ConflictError):
        event_store.update_incident(
            read_twice.model_copy(update={"state": "resolved"}), [event("evt-9")], [ack("act-9")]
        )

    stored = event_store.get_incident("inc-1")
    assert stored is not None and stored.state == "acknowledged"
    assert event_store.events("inc-1") == []
    assert event_store.pending_actions() == []


def test_events_keep_their_order(event_store: EventStore):
    event_store.create_incident(incident(), [event("evt-1")])
    for event_id in ["evt-3", "evt-2", "evt-4"]:
        event_store.append_event(event(event_id))

    assert [e.id for e in event_store.events("inc-1")] == ["evt-1", "evt-3", "evt-2", "evt-4"]


def test_delivered_actions_leave_the_outbox(event_store: EventStore):
    event_store.create_incident(incident(), [])
    event_store.update_incident(incident(), [], [ack("act-1"), ack("act-2", sequence=2)])

    event_store.mark_delivered("act-1")

    assert [a.action_id for a in event_store.pending_actions()] == ["act-2"]


def test_find_open_incident_matches_service_window_and_state(event_store: EventStore):
    event_store.create_incident(incident("inc-old", opened_at=NOW - timedelta(hours=1)), [])
    event_store.create_incident(incident("inc-search", service="search"), [])
    event_store.create_incident(incident("inc-closed", state="closed"), [])
    event_store.create_incident(incident("inc-open"), [])

    found = event_store.find_open_incident("checkout", NOW - timedelta(minutes=15))

    assert found is not None and found.id == "inc-open"
    assert event_store.find_open_incident("inventory", NOW - timedelta(minutes=15)) is None


def test_an_approval_can_be_used_once(event_store: EventStore):
    approval = Approval(
        id="apr-1",
        incident_id="inc-1",
        action_name="rollback_deploy",
        params_hash="abc",
        approver=Principal(type="human", id="user-1"),
        policy_id="default",
        policy_version=1,
        created_at=NOW,
        expires_at=NOW + timedelta(minutes=30),
    )
    event_store.add_approval(approval)

    used = event_store.use_approval("apr-1", NOW)

    assert used == approval.model_copy(update={"used_at": NOW})
    assert event_store.use_approval("apr-1", NOW) is None
    assert event_store.use_approval("apr-unknown", NOW) is None


def test_incidents_are_listed_newest_first(event_store: EventStore):
    for n, minutes in enumerate([10, 30, 20]):
        event_store.create_incident(
            incident(f"inc-{n}", opened_at=NOW + timedelta(minutes=minutes)), []
        )

    assert [i.id for i in event_store.list_incidents()] == ["inc-1", "inc-2", "inc-0"]
    assert [i.id for i in event_store.list_incidents(limit=1)] == ["inc-1"]


def test_find_incident_for_alert_returns_the_newest_one_grouping_it(event_store: EventStore):
    event_store.create_incident(incident("inc-old", opened_at=NOW - timedelta(hours=1)), [])
    event_store.create_incident(incident("inc-new"), [])
    other = AlertRef(source="alertmanager", source_alert_id="fp-9", status="firing")
    event_store.create_incident(incident("inc-other", alerts=(other,)), [])

    found = event_store.find_incident_for_alert("legacy-monitor", "chk-1")

    assert found is not None and found.id == "inc-new"
    assert event_store.find_incident_for_alert("legacy-monitor", "chk-unknown") is None


def test_record_alert_reports_duplicates(event_store: EventStore):
    alert = AlertEvent(
        source="legacy-monitor",
        source_alert_id="chk-1",
        status="firing",
        service="checkout",
        alert_type="error_rate",
        summary="checkout-http-5xx is failing",
        fired_at=NOW,
    )

    assert event_store.record_alert(alert)
    assert not event_store.record_alert(alert)
    assert event_store.record_alert(alert.model_copy(update={"status": "resolved"}))
    assert event_store.record_alert(
        alert.model_copy(update={"fired_at": NOW + timedelta(seconds=1)})
    )
