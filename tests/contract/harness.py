"""Contract test harness: every port's suite runs against each implementation registered here.

To register an implementation, add a factory to IMPLEMENTATIONS under its port. A factory takes
pytest's tmp_path and returns a fresh instance, or a harness for ports whose effects can't be
seen through the port itself. A port with no implementation yet shows its suite as skipped.
"""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from incimesh.adapters.local.inbox import InboxNotifier
from incimesh.adapters.local.sqlite import (
    Database,
    LocalScheduler,
    SqliteEventStore,
    SqliteSettingsStore,
)
from incimesh.core.ports import ActionAdapter, IntakeAdapter, Notifier, Scheduler
from incimesh.core.scenario import ScenarioAlert
from incimesh.sources.sim_alertmanager import SimAlertmanager
from incimesh.sources.sim_legacy_monitor import SimLegacyMonitor
from incimesh.sources.sim_system import SIM_SCHEMA, SimSource, SimSystem

AT = datetime(2026, 11, 24, 14, 5, tzinfo=UTC)


@dataclass
class SchedulerHarness:
    scheduler: Scheduler
    run_due: Callable[[datetime], Sequence[Mapping[str, str]]]
    """Runs the jobs due at the given time and returns their payloads."""


@dataclass
class NotifierHarness:
    notifier: Notifier
    pages: Callable[[], list[tuple[str, str | None]]]
    """(incident ID, person's name) for each page delivered, in order."""


@dataclass
class IntakeHarness:
    adapter: IntakeAdapter
    firing: Mapping[str, Any]
    """The source's payload for a firing checkout error-rate alert."""
    resolved: Mapping[str, Any]
    """The same alert, resolved."""


@dataclass
class ActionHarness:
    adapter: ActionAdapter
    applied: Callable[[], list[str]]
    """The action IDs the source system has applied, in order."""


def sqlite_event_store(tmp: Path) -> SqliteEventStore:
    return SqliteEventStore(Database(tmp / "incimesh.db"))


def sqlite_settings_store(tmp: Path) -> SqliteSettingsStore:
    return SqliteSettingsStore(Database(tmp / "incimesh.db"))


def local_scheduler(tmp: Path) -> SchedulerHarness:
    scheduler = LocalScheduler(Database(tmp / "incimesh.db"))
    return SchedulerHarness(scheduler, scheduler.run_due)


def inbox_notifier(tmp: Path) -> NotifierHarness:
    store = sqlite_event_store(tmp)

    def pages() -> list[tuple[str, str | None]]:
        return [(e.incident_id, e.data["to"]) for e in store.events("inc-1") if e.type == "page"]

    return NotifierHarness(InboxNotifier(store), pages)


def simulated[S: SimSource](cls: type[S], tmp: Path) -> S:
    system = SimSystem(Database(tmp / "sim.db", SIM_SCHEMA), "source-1")
    return cls("source-1", system, approve_silence=lambda action: False)


ALERTS = {
    SimAlertmanager: ScenarioAlert(source="cloudwatch-prod", metric="error_rate", threshold=0.05),
    SimLegacyMonitor: ScenarioAlert(source="legacy-monitor", check="checkout-http-5xx"),
}


def sim_alertmanager_intake(tmp: Path) -> IntakeHarness:
    sim = simulated(SimAlertmanager, tmp)
    alert = ALERTS[SimAlertmanager]
    return IntakeHarness(
        sim,
        sim.fire(alert, "checkout", AT),
        sim.fire(alert, "checkout", AT + timedelta(minutes=5), "resolved"),
    )


def sim_legacy_monitor_intake(tmp: Path) -> IntakeHarness:
    sim = simulated(SimLegacyMonitor, tmp)
    alert = ALERTS[SimLegacyMonitor]
    return IntakeHarness(
        sim,
        sim.fire(alert, "checkout", AT),
        sim.fire(alert, "checkout", AT + timedelta(minutes=5), "resolved"),
    )


def sim_alertmanager_actions(tmp: Path) -> ActionHarness:
    sim = simulated(SimAlertmanager, tmp)
    return ActionHarness(sim, sim.system.applied)


def sim_legacy_monitor_actions(tmp: Path) -> ActionHarness:
    sim = simulated(SimLegacyMonitor, tmp)
    return ActionHarness(sim, sim.system.applied)


IMPLEMENTATIONS: dict[str, list[Callable[[Path], Any]]] = {
    "event_store": [sqlite_event_store],
    "settings_store": [sqlite_settings_store],
    "blob_store": [],
    "retriever": [],
    "scheduler": [local_scheduler],
    "notifier": [inbox_notifier],
    "intake": [sim_alertmanager_intake, sim_legacy_monitor_intake],
    "action_adapter": [sim_alertmanager_actions, sim_legacy_monitor_actions],
}
