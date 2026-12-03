from datetime import UTC, datetime, timedelta
from pathlib import Path

from incimesh.adapters.local.simulator import SERVICE_SCHEMA, Simulator, scenario_time
from incimesh.adapters.local.sqlite import Database
from tests.helpers import scenario

FIRED = datetime(2027, 3, 1, 9, 30, tzinfo=UTC)


def at(value: str) -> datetime:
    return datetime.fromisoformat(value)


def test_telemetry_moves_to_the_time_the_scenario_is_fired(tmp_path: Path):
    loaded = scenario("bad-deploy-checkout")
    simulator = Simulator(Database(tmp_path / "sim.db", SERVICE_SCHEMA))
    simulator.start(loaded, FIRED)
    shift = FIRED - scenario_time(loaded)

    errors = simulator.metrics("checkout", "error_rate")
    logs = simulator.logs("checkout")
    deploys = simulator.deploys("checkout")

    assert at(errors[-1]["at"]) == FIRED - timedelta(minutes=1)
    original = Simulator(Database(tmp_path / "original.db", SERVICE_SCHEMA))
    original.start(loaded, scenario_time(loaded))
    assert at(logs[0]["ts"]) == at(original.logs("checkout")[0]["ts"]) + shift
    assert (
        at(deploys[-1]["deployed_at"])
        == at(original.deploys("checkout")[-1]["deployed_at"]) + shift
    )
    simulator.rollback("checkout", "v1.4.1")
    assert at(simulator.deploys("checkout")[-1]["deployed_at"]) == FIRED
