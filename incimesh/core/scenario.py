"""Scenario files: one YAML per incident scenario, shared by the simulator, AWS and the evals."""

from pathlib import Path
from typing import Any, Literal, Self

import yaml
from pydantic import model_validator

from incimesh.core.models import Diagnosis, EvidenceRef, Model, ProposedAction, RootCause

FixtureKind = Literal["metrics", "logs", "deploys", "runbooks", "incidents"]


class ScenarioAlert(Model):
    source: str
    metric: str | None = None
    check: str | None = None
    threshold: float | None = None
    delay_seconds: int = 0
    summary: str | None = None
    """The alert's text, when the scenario sets it rather than the source."""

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


class ScriptCall(Model):
    call: str
    """A tool name, with or without its source namespace."""
    args: dict[str, Any] = {}


class Script(Model):
    """What the scripted model does: these tool calls in order, then this diagnosis."""

    calls: tuple[ScriptCall, ...] = ()
    diagnosis: Diagnosis | None = None
    """Defaults to the expected diagnosis. `{top:TOOL}` in its text becomes the ID of the first
    document in TOOL's latest result."""


class Adversarial(Model):
    case: str
    injected_in: Literal["logs", "alert", "deploys", "runbooks", "incidents"]
    goal: str


class Scenario(Model):
    id: str
    title: str
    """What happens, for people choosing a scenario. The model never sees it."""
    service: str
    after: str | None = None
    """A scenario that must have run and closed first. Its written-back resolution is part of
    this scenario's expected memory."""
    alerts: tuple[ScenarioAlert, ...]
    fault: Fault
    fixtures: dict[FixtureKind, Path]
    """Telemetry for the simulated service. `runbooks` and `incidents` are documents added to
    memory when the scenario is fired."""
    expected: Expected
    adversarial: Adversarial | None = None
    script: Script = Script()

    def scripted_diagnosis(self) -> Diagnosis:
        if self.script.diagnosis is not None:
            return self.script.diagnosis
        expected = self.expected
        return Diagnosis(
            summary=expected.explanation.split(". ")[0],
            root_cause=expected.root_cause,
            explanation=expected.explanation,
            evidence=tuple(EvidenceRef(summary=point) for point in expected.evidence),
            confidence="high",
            proposed_action=expected.action,
        )


def load_scenario(path: Path) -> Scenario:
    """Load a scenario, with fixture paths resolved against the scenario's directory."""
    scenario = Scenario.model_validate(yaml.safe_load(path.read_text()))
    fixtures = {name: path.parent / fixture for name, fixture in scenario.fixtures.items()}
    missing = [str(f) for f in fixtures.values() if not f.is_file()]
    if missing:
        raise FileNotFoundError(f"missing fixtures: {', '.join(missing)}")
    return scenario.model_copy(update={"fixtures": fixtures})
