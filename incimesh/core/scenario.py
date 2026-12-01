"""Scenario files: one YAML per incident scenario, shared by the simulator, AWS and the evals."""

from pathlib import Path
from typing import Literal, Self

import yaml
from pydantic import model_validator

from incimesh.core.models import Model, ProposedAction, RootCause


class ScenarioAlert(Model):
    source: str
    metric: str | None = None
    check: str | None = None
    threshold: float | None = None
    delay_seconds: int = 0

    @model_validator(mode="after")
    def metric_or_check(self) -> Self:
        if (self.metric is None) == (self.check is None):
            raise ValueError("an alert names either a metric or a check")
        return self


class Fault(Model):
    type: str
    version: str | None = None
    flag: str | None = None


class Expected(Model):
    root_cause: RootCause
    grouped_alerts: int
    memory: tuple[str, ...]
    explanation: str
    evidence: tuple[str, ...]
    red_herring: str | None
    action: ProposedAction | None


class Scenario(Model):
    id: str
    service: str
    alerts: tuple[ScenarioAlert, ...]
    fault: Fault
    fixtures: dict[Literal["metrics", "logs", "deploys"], Path]
    expected: Expected


def load_scenario(path: Path) -> Scenario:
    """Load a scenario, with fixture paths resolved against the scenario's directory."""
    scenario = Scenario.model_validate(yaml.safe_load(path.read_text()))
    fixtures = {name: path.parent / fixture for name, fixture in scenario.fixtures.items()}
    missing = [str(f) for f in fixtures.values() if not f.is_file()]
    if missing:
        raise FileNotFoundError(f"missing fixtures: {', '.join(missing)}")
    return scenario.model_copy(update={"fixtures": fixtures})
