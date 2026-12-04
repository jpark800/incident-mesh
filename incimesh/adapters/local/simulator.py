"""The simulated service: the local stand-in for the demo service and its telemetry.

Firing a scenario starts it on the scenario's fixtures. Metrics, logs and deploys come from them,
moved in time so that the scenario's time is the moment it was fired (#106), and actions change the
service's state. Once an action fixes the scenario's fault, its metrics return to their level before
the fault. The state is kept where every process sees it: in `sim.db` locally, and in DynamoDB on
AWS. Fixture paths are kept relative to the scenarios directory, which each process has its own copy
of.
"""

import json
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Protocol

from incimesh.adapters.local.sqlite import Database
from incimesh.core.models import Model
from incimesh.core.scenario import FixtureKind, Scenario

SERVICE_SCHEMA = """
CREATE TABLE IF NOT EXISTS sim_services (service TEXT PRIMARY KEY, state TEXT NOT NULL);
"""


class ServiceState(Model):
    scenario: Scenario
    started_at: datetime
    live_version: str | None
    flags: dict[str, bool] = {}
    concurrency: int | None = None
    rollbacks: tuple[dict[str, str], ...] = ()


class ServiceStates(Protocol):
    """Where the simulator keeps each service's state, as JSON."""

    def load(self, service: str) -> str | None: ...

    def save(self, service: str, state: str) -> None: ...


class SqliteServiceStates:
    def __init__(self, database: Database):
        self.db = database

    def load(self, service: str) -> str | None:
        with self.db.transaction() as db:
            row = db.execute(
                "SELECT state FROM sim_services WHERE service = ?", (service,)
            ).fetchone()
        return None if row is None else row[0]

    def save(self, service: str, state: str) -> None:
        with self.db.transaction() as db:
            db.execute("INSERT OR REPLACE INTO sim_services VALUES (?, ?)", (service, state))


class Simulator:
    def __init__(self, states: ServiceStates, scenarios_dir: Path):
        self.states = states
        self.root = scenarios_dir.resolve()

    def start(self, scenario: Scenario, at: datetime) -> None:
        """Start the service on the scenario, fired at `at`."""
        deploys: list[dict[str, Any]] = (
            self._read(scenario, "deploys") if "deploys" in scenario.fixtures else []
        )
        live: str | None = deploys[-1]["version"] if deploys else None
        self._save(ServiceState(scenario=scenario, started_at=at, live_version=live))

    def scenario(self, service: str) -> Scenario | None:
        state = self._load(service)
        return state.scenario if state else None

    def started_at(self, service: str) -> datetime | None:
        """When the service's scenario was fired, or None if none has been."""
        state = self._load(service)
        return state.started_at if state else None

    def state(self, service: str) -> ServiceState:
        state = self._load(service)
        if state is None:
            raise LookupError(f"no data for service {service}")
        return state

    def metrics(self, service: str, metric: str) -> list[dict[str, Any]]:
        state = self.state(service)
        all_metrics = self._read(state.scenario, "metrics")
        if metric not in all_metrics:
            raise LookupError(f"no metric {metric}; {service} has {', '.join(all_metrics)}")
        points = shifted(all_metrics[metric], "at", state)
        if self.recovered(service):
            last = datetime.fromisoformat(points[-1]["at"])
            points = points + [
                {"at": iso(last + timedelta(minutes=n)), "value": points[0]["value"]}
                for n in (2, 3, 4)
            ]
        return points

    def logs(self, service: str) -> list[dict[str, Any]]:
        state = self.state(service)
        if "logs" not in state.scenario.fixtures:
            raise LookupError(f"logs are unavailable for {service}")
        lines = state.scenario.fixtures["logs"].read_text().splitlines()
        return shifted([json.loads(line) for line in lines], "ts", state)

    def deploys(self, service: str) -> list[dict[str, Any]]:
        state = self.state(service)
        return [
            *shifted(self._read(state.scenario, "deploys"), "deployed_at", state),
            *state.rollbacks,
        ]

    def rollback(self, service: str, to_version: str) -> str:
        state = self.state(service)
        if to_version not in {deploy["version"] for deploy in self.deploys(service)}:
            raise LookupError(f"{service} has no version {to_version}")
        rollback = {
            "version": to_version,
            "deployed_at": iso(state.started_at),
            "deployed_by": "incimesh",
            "note": f"Rollback from {state.live_version}",
        }
        self._save(
            state.model_copy(
                update={"live_version": to_version, "rollbacks": (*state.rollbacks, rollback)}
            )
        )
        return f"{service} now runs {to_version}"

    def toggle_flag(self, service: str, flag: str, enabled: bool) -> str:
        state = self.state(service)
        self._save(state.model_copy(update={"flags": state.flags | {flag: enabled}}))
        return f"{flag} is now {'on' if enabled else 'off'} for {service}"

    def set_concurrency(self, service: str, limit: int) -> str:
        self._save(self.state(service).model_copy(update={"concurrency": limit}))
        return f"{service} concurrency is now limited to {limit}"

    def recovered(self, service: str) -> bool:
        """Whether the changes made so far fix the scenario's fault."""
        state = self.state(service)
        fault = state.scenario.fault
        match fault.type:
            case "bad_deploy":
                return state.live_version != fault.version
            case "feature_flag":
                return state.flags.get(fault.flag or "") is False
            case "traffic_surge":
                return state.concurrency is not None
            case _:
                return False

    @staticmethod
    def _read(scenario: Scenario, kind: FixtureKind) -> Any:
        return read_fixture(scenario, kind)

    def _load(self, service: str) -> ServiceState | None:
        saved = self.states.load(service)
        if saved is None:
            return None
        state = ServiceState.model_validate_json(saved)
        fixtures = {kind: self.root / path for kind, path in state.scenario.fixtures.items()}
        return state.model_copy(
            update={"scenario": state.scenario.model_copy(update={"fixtures": fixtures})}
        )

    def _save(self, state: ServiceState) -> None:
        fixtures = {
            kind: path.resolve().relative_to(self.root)
            if path.resolve().is_relative_to(self.root)
            else path.resolve()
            for kind, path in state.scenario.fixtures.items()
        }
        scenario = state.scenario.model_copy(update={"fixtures": fixtures})
        self.states.save(
            scenario.service, state.model_copy(update={"scenario": scenario}).model_dump_json()
        )


def scenario_time(scenario: Scenario) -> datetime:
    """Time in the scenario's world: just after its last metric point."""
    metrics: dict[str, list[dict[str, Any]]] = read_fixture(scenario, "metrics")
    points = [p for series in metrics.values() for p in series]
    return max(datetime.fromisoformat(p["at"]) for p in points) + timedelta(minutes=1)


def shifted(rows: list[dict[str, Any]], field: str, state: ServiceState) -> list[dict[str, Any]]:
    """The rows with `field` moved by the time between the scenario's time and its firing."""
    shift = state.started_at - scenario_time(state.scenario)
    return [row | {field: iso(datetime.fromisoformat(row[field]) + shift)} for row in rows]


def read_fixture(scenario: Scenario, kind: FixtureKind) -> Any:
    return json.loads(scenario.fixtures[kind].read_text())


def iso(at: datetime) -> str:
    return at.isoformat().replace("+00:00", "Z")
