"""Shared test setup: a local runtime with the scripted model, and firing scenarios into it."""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

from incimesh.adapters.local.bm25 import StoredMemory
from incimesh.adapters.local.simulator import Simulator
from incimesh.app.composition import Runtime, build
from incimesh.app.config import Config
from incimesh.core.models import Incident, IncidentEvent, MemoryDocument, RosterEntry, Settings
from incimesh.core.scenario import Scenario, load_scenario

ROOT = Path(__file__).resolve().parent.parent
LOCAL_SOURCES = ROOT / "config" / "local" / "sources.yaml"
NOW = datetime(2026, 11, 24, 14, 5, tzinfo=UTC)


class Clock:
    def __init__(self, start: datetime = NOW) -> None:
        self.now = start

    def __call__(self) -> datetime:
        return self.now

    def advance(self, minutes: float) -> None:
        self.now += timedelta(minutes=minutes)


def config(data_dir: Path, workers: int = 0) -> Config:
    return Config(
        sources_file=LOCAL_SOURCES,
        data_dir=data_dir,
        scenarios_dir=ROOT / "scenarios",
        memory_dir=ROOT / "data",
        investigation_workers=workers,
    )


def local_runtime(
    data_dir: Path,
    roster: tuple[str, ...] = ("Ana", "Ben"),
    workers: int = 0,
    clock: Callable[[], datetime] | None = None,
) -> Runtime:
    runtime = build(config(data_dir, workers), clock=clock or Clock())
    runtime.settings.save(Settings(roster=tuple(RosterEntry(name=name) for name in roster)))
    return runtime


def scenario(scenario_id: str) -> Scenario:
    return load_scenario(ROOT / "scenarios" / f"{scenario_id}.yaml")


def fire(runtime: Runtime, scenario_id: str) -> Incident:
    """Start the simulated service on the scenario and fire its alerts, without waiting."""
    loaded = scenario(scenario_id)
    runtime.load(loaded)
    incident = None
    for alert in loaded.alerts:
        for _, opened in runtime.fire_alert(loaded, alert):
            incident = opened or incident
    assert incident is not None
    return incident


def settle(runtime: Runtime) -> None:
    """Run the jobs that are due, and those they schedule, until none are left."""
    for _ in range(5):
        runtime.tick()
        runtime.runner.wait()


def current(runtime: Runtime, incident_id: str) -> Incident:
    incident = runtime.store.get_incident(incident_id)
    assert incident is not None
    return incident


def events(runtime: Runtime, incident_id: str, type: str | None = None) -> list[IncidentEvent]:
    return [e for e in runtime.store.events(incident_id) if type is None or e.type == type]


def types(runtime: Runtime, incident_id: str) -> list[str]:
    return [e.type for e in runtime.store.events(incident_id)]


def memory(runtime: Runtime) -> dict[str, MemoryDocument]:
    """The documents in a local runtime's memory, by ID."""
    assert isinstance(runtime.retriever, StoredMemory)
    return runtime.retriever.documents


def simulator(runtime: Runtime) -> Simulator:
    """The runtime's simulated service, for tests that look at its state."""
    assert isinstance(runtime.simulator, Simulator)
    return runtime.simulator
