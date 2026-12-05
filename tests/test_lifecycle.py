import threading
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from incimesh.adapters.local.inbox import InboxNotifier
from incimesh.adapters.local.sqlite import (
    Database,
    LocalScheduler,
    SqliteEventStore,
    SqliteSettingsStore,
)
from incimesh.core.lifecycle import IncidentNotFound, InvalidTransition, Lifecycle
from incimesh.core.models import Actor, AlertEvent, Incident, Owner, RosterEntry, Settings
from incimesh.core.ports import ConflictError

START = datetime(2026, 11, 24, 14, 5, tzinfo=UTC)
ANA = Actor(type="human", id="ana")
PAYMENTS = Owner(team="payments", rotation="https://oncall.example.internal/teams/payments")


class Clock:
    def __init__(self) -> None:
        self.now = START

    def __call__(self) -> datetime:
        return self.now

    def advance(self, minutes: float) -> None:
        self.now += timedelta(minutes=minutes)


class World:
    def __init__(self, tmp: Path, roster: tuple[str, ...] = ("Ana", "Ben", "Cy"), **options):
        database = Database(tmp / "incimesh.db")
        self.clock = Clock()
        self.store = SqliteEventStore(database)
        self.settings = SqliteSettingsStore(database)
        self.settings.save(Settings(roster=tuple(RosterEntry(name=name) for name in roster)))
        self.scheduler = LocalScheduler(database)
        self.lifecycle = Lifecycle(
            store=self.store,
            settings=self.settings,
            scheduler=self.scheduler,
            notifier=InboxNotifier(self.store, self.clock),
            owners={"checkout": PAYMENTS},
            clock=self.clock,
            **options,
        )

    def alert(self, source: str = "alertmanager", status: str = "firing", **changes) -> AlertEvent:
        fields = {
            "source": source,
            "source_alert_id": f"{source}-1",
            "status": status,
            "service": "checkout",
            "alert_type": "error_rate",
            "summary": "checkout error_rate above 0.05",
            "fired_at": self.clock(),
        }
        return AlertEvent.model_validate(fields | changes)

    def open(self):
        incident = self.lifecycle.receive(self.alert())
        assert incident is not None
        return incident

    def pages(self, incident_id: str) -> list[str | None]:
        return [e.data["to"] for e in self.store.events(incident_id) if e.type == "page"]

    def tick(self) -> None:
        for payload in self.scheduler.run_due(self.clock()):
            if "watchdog" in payload:
                self.lifecycle.on_watchdog(payload)
            else:
                self.lifecycle.on_timer(payload)


@pytest.fixture
def world(tmp_path: Path) -> World:
    return World(tmp_path)


def test_an_alert_opens_an_incident_and_pages_the_first_person(world: World):
    incident = world.open()

    assert incident.state == "open"
    assert incident.investigation_status is None
    assert incident.owner == PAYMENTS
    assert incident.title == "checkout error_rate above 0.05"
    assert world.pages(incident.id) == ["Ana"]
    assert [e.type for e in world.store.events(incident.id)] == ["opened", "page"]


def test_alerts_grouped_into_an_open_incident_do_not_page_again(world: World):
    incident = world.open()
    world.clock.advance(1)

    grouped = world.lifecycle.receive(world.alert("legacy-monitor"))

    assert grouped is not None and grouped.id == incident.id
    assert [a.source for a in grouped.alerts] == ["alertmanager", "legacy-monitor"]
    assert world.pages(incident.id) == ["Ana"]
    assert len(world.store.list_incidents()) == 1


def test_an_alert_after_the_grouping_window_opens_a_new_incident(world: World):
    incident = world.open()
    world.clock.advance(16)

    later = world.lifecycle.receive(world.alert("legacy-monitor"))

    assert later is not None and later.id != incident.id


def test_duplicate_alerts_are_ignored(world: World):
    alert = world.alert()
    incident = world.lifecycle.receive(alert)

    assert incident is not None
    assert world.lifecycle.receive(alert) is None
    assert [e.type for e in world.store.events(incident.id)] == ["opened", "page"]


def test_escalation_fires_on_timeout_through_the_roster_then_everyone(world: World):
    incident = world.open()

    world.clock.advance(9)
    world.tick()
    assert world.pages(incident.id) == ["Ana"]

    for _ in range(3):
        world.clock.advance(10)
        world.tick()

    assert world.pages(incident.id) == ["Ana", "Ben", "Cy", "Ana", "Ben", "Cy"]


def test_acknowledging_cancels_escalation_and_acknowledges_every_alert(world: World):
    incident = world.open()
    world.lifecycle.receive(world.alert("legacy-monitor"))

    acknowledged = world.lifecycle.acknowledge(incident.id, ANA)
    world.clock.advance(30)
    world.tick()

    assert acknowledged.state == "acknowledged"
    assert world.pages(incident.id) == ["Ana"]
    actions = world.store.pending_actions()
    assert [(a.source, a.action, a.sequence) for a in actions] == [
        ("alertmanager", "acknowledge", 1),
        ("legacy-monitor", "acknowledge", 1),
    ]
    assert all(a.actor == ANA for a in actions)


def test_manual_escalation_pages_the_next_person(world: World):
    incident = world.lifecycle.acknowledge(world.open().id, ANA)

    escalated = world.lifecycle.escalate(incident.id, ANA)
    world.clock.advance(30)
    world.tick()

    assert escalated.escalation_level == 1
    assert world.pages(incident.id) == ["Ana", "Ben"]


def test_concurrent_acknowledgements_cannot_both_succeed(world: World):
    incident = world.open()
    barrier = threading.Barrier(5)
    outcomes: list[str] = []

    def click() -> None:
        barrier.wait()
        try:
            world.lifecycle.acknowledge(incident.id, ANA)
            outcomes.append("acknowledged")
        except (ConflictError, InvalidTransition) as error:
            outcomes.append(type(error).__name__)

    threads = [threading.Thread(target=click) for _ in range(5)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert outcomes.count("acknowledged") == 1
    assert len(world.store.pending_actions()) == 1


def test_resolve_closes_and_emits_resolve_for_every_alert(world: World):
    incident = world.open()
    world.lifecycle.receive(world.alert("legacy-monitor"))
    world.lifecycle.acknowledge(incident.id, ANA)

    closed = world.lifecycle.resolve(incident.id, ANA)

    assert closed.state == "closed"
    assert [e.type for e in world.store.events(incident.id)][-2:] == ["resolved", "closed"]
    resolves = [a for a in world.store.pending_actions() if a.action == "resolve"]
    assert [(a.source, a.sequence) for a in resolves] == [
        ("alertmanager", 2),
        ("legacy-monitor", 2),
    ]


def test_invalid_changes_are_refused(world: World):
    incident = world.lifecycle.resolve(world.open().id, ANA)

    with pytest.raises(InvalidTransition, match="it is closed"):
        world.lifecycle.acknowledge(incident.id, ANA)
    with pytest.raises(IncidentNotFound):
        world.lifecycle.acknowledge("inc-unknown", ANA)


def test_recovery_reported_by_a_source_waits_for_confirmation(world: World):
    incident = world.open()
    world.lifecycle.receive(world.alert("legacy-monitor"))
    world.clock.advance(5)

    recovered = world.lifecycle.receive(world.alert(status="resolved"))

    assert recovered is not None and recovered.state == "open"
    assert [a.status for a in recovered.alerts] == ["resolved", "firing"]
    assert world.store.events(incident.id)[-1].type == "recovery_reported"


def test_auto_close_closes_once_every_alert_has_recovered(tmp_path: Path):
    world = World(tmp_path, auto_close=True)
    incident = world.open()
    world.lifecycle.receive(world.alert("legacy-monitor"))
    world.clock.advance(5)

    world.lifecycle.receive(world.alert(status="resolved"))
    stored = world.store.get_incident(incident.id)
    assert stored is not None and stored.state == "open"

    closed = world.lifecycle.receive(world.alert("legacy-monitor", status="resolved"))
    assert closed is not None and closed.state == "closed"


def test_resolved_alerts_for_a_closed_incident_are_echoes(world: World):
    incident = world.lifecycle.resolve(world.open().id, ANA)
    world.clock.advance(1)

    echo = world.lifecycle.receive(world.alert(status="resolved"))

    assert echo is not None and echo.state == "closed" and echo.version == incident.version
    assert world.store.events(incident.id)[-1].type == "alert_echo"
    assert world.lifecycle.receive(world.alert("unknown", status="resolved")) is None


def test_an_alert_joining_an_acknowledged_incident_is_acknowledged_too(world: World):
    incident = world.lifecycle.acknowledge(world.open().id, ANA)

    world.lifecycle.receive(world.alert("legacy-monitor"))

    actions = world.store.pending_actions()
    assert [(a.source, a.action) for a in actions] == [
        ("alertmanager", "acknowledge"),
        ("legacy-monitor", "acknowledge"),
    ]
    assert actions[-1].incident_id == incident.id


def test_an_alert_that_fires_again_keeps_its_sequence(world: World):
    first = world.open()
    world.lifecycle.acknowledge(first.id, ANA)
    world.lifecycle.resolve(first.id, ANA)
    world.clock.advance(30)

    second = world.lifecycle.receive(world.alert())
    assert second is not None and second.id != first.id
    world.lifecycle.acknowledge(second.id, ANA)

    sequences = [a.sequence for a in world.store.pending_actions()]
    assert sequences == [1, 2, 3]


def test_a_recovered_alert_that_fires_again_rejoins_its_incident(world: World):
    incident = world.open()
    world.lifecycle.receive(world.alert(status="resolved"))
    world.clock.advance(1)

    refired = world.lifecycle.receive(world.alert())

    assert refired is not None and refired.id == incident.id
    assert [a.status for a in refired.alerts] == ["firing"]


def test_with_nobody_on_the_roster_pages_still_reach_the_inbox(tmp_path: Path):
    world = World(tmp_path, roster=())
    incident = world.open()
    world.clock.advance(10)
    world.tick()

    assert world.pages(incident.id) == [None, None]


AGENT = Actor(type="agent", id="investigator")


def stalled(tmp_path: Path) -> tuple[World, Incident, list[Mapping[str, str]]]:
    """An incident whose investigation started, then its process stopped."""
    jobs: list[Mapping[str, str]] = []
    world = World(tmp_path, investigation_jobs=jobs.append)
    incident = world.open()
    world.lifecycle.record(
        incident.id, "investigation_started", AGENT, investigation_status="running"
    )
    return world, incident, jobs


def types(world: World, incident_id: str) -> list[str]:
    return [event.type for event in world.store.events(incident_id)]


def test_the_sweeper_sends_a_stalled_investigation_again_then_fails_it(tmp_path: Path):
    world, incident, jobs = stalled(tmp_path)
    investigate = {"job": "investigate", "incident_id": incident.id}
    assert jobs == [investigate]

    world.clock.advance(15)
    world.tick()
    assert jobs == [investigate] * 2
    assert types(world, incident.id).count("investigation_resumed") == 1

    world.clock.advance(15)
    world.tick()
    assert jobs == [investigate] * 3

    world.clock.advance(15)
    world.tick()
    assert jobs == [investigate] * 3
    assert status(world, incident.id) == "failed"
    [failed] = [e for e in world.store.events(incident.id) if e.type == "investigation_failed"]
    assert failed.data == {"error": "stopped without finishing: nothing new for 15 minutes"}
    # Paging never waited for the investigation.
    assert world.pages(incident.id)[:2] == ["Ana", "Ben"]


def test_the_sweeper_leaves_a_run_alone_while_it_makes_progress(tmp_path: Path):
    world, incident, jobs = stalled(tmp_path)

    for _ in range(4):
        world.clock.advance(10)
        world.lifecycle.record(incident.id, "tool_called", AGENT, {"tool": "query_metrics"})
        world.tick()

    assert len(jobs) == 1
    assert "investigation_resumed" not in types(world, incident.id)


def test_the_sweeper_leaves_a_run_that_finished_or_awaits_a_decision(tmp_path: Path):
    world, incident, jobs = stalled(tmp_path)
    world.lifecycle.record(
        incident.id, "diagnosis", AGENT, investigation_status="awaiting_decision"
    )

    world.clock.advance(60)
    world.tick()

    assert len(jobs) == 1
    assert status(world, incident.id) == "awaiting_decision"


def test_the_sweeper_starts_an_investigation_whose_job_was_lost(tmp_path: Path):
    jobs: list[Mapping[str, str]] = []
    world = World(tmp_path, investigation_jobs=jobs.append)
    incident = world.open()

    world.clock.advance(15)
    world.tick()

    assert jobs == [{"job": "investigate", "incident_id": incident.id}] * 2


def status(world: World, incident_id: str) -> str | None:
    found = world.store.get_incident(incident_id)
    assert found is not None
    return found.investigation_status
