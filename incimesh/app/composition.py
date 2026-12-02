"""The composition root: the one place that reads configuration and picks implementations."""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from incimesh.adapters.local.inbox import InboxNotifier
from incimesh.adapters.local.sqlite import (
    Database,
    LocalScheduler,
    SqliteEventStore,
    SqliteSettingsStore,
)
from incimesh.app.config import Config, Service, SourceConfig, load_sources
from incimesh.core.approvals import use_silence_approval
from incimesh.core.lifecycle import Lifecycle
from incimesh.core.models import AlertAction, utc_now
from incimesh.core.outbox import deliver_pending
from incimesh.sources.sim_alertmanager import SimAlertmanager
from incimesh.sources.sim_legacy_monitor import SimLegacyMonitor
from incimesh.sources.sim_system import SIM_SCHEMA, SimSystem

SIMULATED_SOURCES = {"sim_alertmanager": SimAlertmanager, "sim_legacy_monitor": SimLegacyMonitor}


@dataclass(frozen=True)
class Runtime:
    config: Config
    sources: tuple[SourceConfig, ...]
    services: dict[str, Service]
    store: SqliteEventStore
    settings: SqliteSettingsStore
    scheduler: LocalScheduler
    lifecycle: Lifecycle
    sims: dict[str, SimAlertmanager | SimLegacyMonitor]
    clock: Callable[[], datetime]

    def sim_for(self, scenario_source: str) -> SimAlertmanager | SimLegacyMonitor:
        """The simulated source that fires a scenario's alerts for this source ID."""
        for source in self.sources:
            if scenario_source in (source.id, source.simulates):
                return self.sims[source.id]
        raise KeyError(f"no source in {self.config.sources_file} fires {scenario_source} alerts")

    def tick(self) -> None:
        """Run the escalation checks that are due, then deliver the outbox."""
        for payload in self.scheduler.run_due(self.clock()):
            self.lifecycle.on_timer(payload)
        deliver_pending(self.store, self.sims, self.clock)


def build(config: Config, clock: Callable[[], datetime] = utc_now) -> Runtime:
    catalog = load_sources(config.sources_file)
    unavailable = {s.type for s in catalog.sources} - SIMULATED_SOURCES.keys()
    if unavailable:
        raise ValueError(f"the {config.profile} profile has no adapter for {sorted(unavailable)}")

    database = Database(config.data_dir / "incimesh.db")
    store = SqliteEventStore(database)
    settings = SqliteSettingsStore(database)
    scheduler = LocalScheduler(database)
    lifecycle = Lifecycle(
        store=store,
        settings=settings,
        scheduler=scheduler,
        notifier=InboxNotifier(store, clock),
        owners={name: service.owner for name, service in catalog.services.items()},
        clock=clock,
        grouping_window=config.grouping_window,
        auto_close=config.auto_close,
    )

    def approve_silence(action: AlertAction) -> bool:
        return use_silence_approval(store, action, clock())

    sim_database = Database(config.data_dir / "sim.db", SIM_SCHEMA)
    sims: dict[str, SimAlertmanager | SimLegacyMonitor] = {}
    for source in catalog.sources:
        sim = SIMULATED_SOURCES[source.type](
            source.id, SimSystem(sim_database, source.id), approve_silence, clock
        )
        if isinstance(sim, SimLegacyMonitor):
            sim.on_notify = notify_intake(lifecycle, sim)
        sims[source.id] = sim

    return Runtime(
        config=config,
        sources=catalog.sources,
        services=catalog.services,
        store=store,
        settings=settings,
        scheduler=scheduler,
        lifecycle=lifecycle,
        sims=sims,
        clock=clock,
    )


def notify_intake(
    lifecycle: Lifecycle, sim: SimLegacyMonitor
) -> Callable[[Mapping[str, Any]], None]:
    def receive(payload: Mapping[str, Any]) -> None:
        for event in sim.to_events(payload):
            lifecycle.receive(event)

    return receive
