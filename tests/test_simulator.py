import shutil
from datetime import UTC, datetime, timedelta
from pathlib import Path

from incimesh.adapters.local.simulator import (
    SERVICE_SCHEMA,
    Simulator,
    SqliteServiceStates,
    scenario_time,
)
from incimesh.adapters.local.sqlite import Database
from tests.helpers import ROOT, scenario

FIRED = datetime(2027, 3, 1, 9, 30, tzinfo=UTC)


def at(value: str) -> datetime:
    return datetime.fromisoformat(value)


def simulator_on(path: Path, scenarios: Path = ROOT / "scenarios") -> Simulator:
    return Simulator(SqliteServiceStates(Database(path, SERVICE_SCHEMA)), scenarios)


def test_telemetry_moves_to_the_time_the_scenario_is_fired(tmp_path: Path):
    loaded = scenario("bad-deploy-checkout")
    simulator = simulator_on(tmp_path / "sim.db")
    simulator.start(loaded, FIRED)
    shift = FIRED - scenario_time(loaded)

    errors = simulator.metrics("checkout", "error_rate")
    logs = simulator.logs("checkout")
    deploys = simulator.deploys("checkout")

    assert at(errors[-1]["at"]) == FIRED - timedelta(minutes=1)
    original = simulator_on(tmp_path / "original.db")
    original.start(loaded, scenario_time(loaded))
    assert at(logs[0]["ts"]) == at(original.logs("checkout")[0]["ts"]) + shift
    assert (
        at(deploys[-1]["deployed_at"])
        == at(original.deploys("checkout")[-1]["deployed_at"]) + shift
    )
    simulator.rollback("checkout", "v1.4.1")
    assert at(simulator.deploys("checkout")[-1]["deployed_at"]) == FIRED


def test_a_process_with_its_own_copy_of_the_scenarios_reads_the_same_state(tmp_path: Path):
    """On AWS, each Lambda and the agent unpack the scenarios to a path of their own."""
    copy = tmp_path / "elsewhere"
    shutil.copytree(ROOT / "scenarios", copy)
    simulator_on(tmp_path / "sim.db").start(scenario("bad-deploy-checkout"), FIRED)
    other = simulator_on(tmp_path / "sim.db", copy)

    fixtures = other.state("checkout").scenario.fixtures
    assert all(path.is_relative_to(copy.resolve()) for path in fixtures.values())
    assert other.metrics("checkout", "error_rate")
