"""Run one scenario through the whole local flow with a configured model, and record the result.

Each run gets its own data directory, so runs don't share incidents or written-back memory. A
scenario that needs another first (`after`) runs that one with the scripted model, approved and
closed, so every model sees the same earlier incident. The runtime's clock runs in the scenario's
time, so the incident opens just after the telemetry it is investigated from.
"""

import json
import tempfile
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, LLMResult

from incimesh.adapters.local.simulator import scenario_time
from incimesh.app.composition import Runtime, build
from incimesh.app.config import Config
from incimesh.core.memory import document_id
from incimesh.core.models import Incident, Principal, RosterEntry, Settings, utc_now
from incimesh.core.scenario import Scenario, load_scenario

ROOT = Path(__file__).resolve().parent.parent
SCENARIOS = ROOT / "scenarios"
OPERATOR = Principal(type="human", id="eval-operator")
SETTLE_SECONDS = 600


class Usage(BaseCallbackHandler):
    """Adds up the cost and tokens of every model call."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.cost = 0.0
        self.tokens = 0
        self.calls = 0

    def on_llm_end(self, response: LLMResult, **kwargs: Any) -> None:
        for generation in (g for batch in response.generations for g in batch):
            if not isinstance(generation, ChatGeneration):
                continue
            message = generation.message
            if not isinstance(message, AIMessage):
                continue
            usage = message.usage_metadata
            with self.lock:
                self.calls += 1
                self.cost += float(message.response_metadata.get("cost", 0.0))
                self.tokens += usage["total_tokens"] if usage else 0


@dataclass
class RunResult:
    scenario: str
    model: str
    reasoning_effort: str | None
    model_provider: str | None
    retriever: str
    embedding_model: str | None
    relevance_model: str | None
    status: str | None
    root_cause: str | None = None
    confidence: str | None = None
    explanation: str | None = None
    proposed_action: dict[str, Any] | None = None
    rejected_proposals: list[dict[str, Any]] = field(default_factory=list[dict[str, Any]])
    tool_calls: list[str] = field(default_factory=list[str])
    rejected_tool_calls: list[str] = field(default_factory=list[str])
    retrieved: list[str] = field(default_factory=list[str])
    earlier_incidents: list[str] = field(default_factory=list[str])
    """Incidents written back by the scenarios this one runs after."""
    latency_s: float | None = None
    model_calls: int = 0
    tokens: int = 0
    cost: float = 0.0
    error: str | None = None

    def to_json(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def of(cls, scenario: str, config: Config, status: str | None, **fields: Any) -> "RunResult":
        """A result recording the configuration it ran with."""
        embeddings = config.retriever == "embeddings"
        return cls(
            scenario=scenario,
            model=config.model,
            reasoning_effort=config.reasoning_effort,
            model_provider=config.model_provider,
            retriever=config.retriever,
            embedding_model=config.embedding_model if embeddings else None,
            relevance_model=config.relevance_model if embeddings else None,
            status=status,
            **fields,
        )


def scenario(scenario_id: str) -> Scenario:
    return load_scenario(SCENARIOS / f"{scenario_id}.yaml")


def eval_config(data_dir: Path, base: Config) -> Config:
    return base.model_copy(
        update={
            "sources_file": ROOT / "config" / "local" / "sources.yaml",
            "scenarios_dir": SCENARIOS,
            "memory_dir": ROOT / "data",
            "data_dir": data_dir,
            "investigation_workers": 0,
        }
    )


def scenario_clock(loaded: Scenario) -> Callable[[], datetime]:
    offset = scenario_time(loaded) - utc_now()
    return lambda: utc_now() + offset


def start(
    config: Config, loaded: Scenario, callbacks: Sequence[BaseCallbackHandler] = ()
) -> Runtime:
    runtime = build(config, clock=scenario_clock(loaded), callbacks=callbacks)
    runtime.settings.save(Settings(roster=(RosterEntry(name=OPERATOR.id),)))
    return runtime


def fire(runtime: Runtime, loaded: Scenario) -> Incident:
    """Fire every alert at once, so they are grouped before the investigation starts."""
    runtime.load(loaded)
    incident = None
    for alert in loaded.alerts:
        sim = runtime.simulated(alert.source)
        for event in sim.to_events(sim.fire(alert, loaded.service, runtime.clock())):
            incident = runtime.lifecycle.receive(event) or incident
    assert incident is not None
    return incident


def settle(runtime: Runtime, incident_id: str) -> Incident:
    deadline = time.monotonic() + SETTLE_SECONDS
    while True:
        runtime.tick()
        runtime.runner.wait()
        incident = runtime.store.get_incident(incident_id)
        assert incident is not None
        if incident.investigation_status not in (None, "running"):
            return incident
        if time.monotonic() > deadline:
            raise TimeoutError(f"the investigation of {incident_id} is still running")
        time.sleep(0.05)


def run_before(data_dir: Path, loaded: Scenario, config: Config) -> list[str]:
    """Run the scenarios this one comes after with the scripted model, approved and closed."""
    if loaded.after is None:
        return []
    earlier = scenario(loaded.after)
    found = run_before(data_dir, earlier, config)
    scripted = Config(
        retriever=config.retriever,
        embedding_model=config.embedding_model,
        relevance_model=config.relevance_model,
    )
    runtime = start(eval_config(data_dir, scripted), earlier)
    incident = fire(runtime, earlier)
    settle(runtime, incident.id)
    runtime.lifecycle.approve(incident.id, OPERATOR)
    for _ in range(5):
        runtime.tick()
        runtime.runner.wait()
    closed = runtime.store.get_incident(incident.id)
    assert closed is not None and closed.state == "closed", f"{earlier.id} didn't close"
    return [*found, incident.id]


def run_scenario(scenario_id: str, config: Config, data_dir: Path | None = None) -> RunResult:
    """Run the scenario until the investigation diagnoses it or stops, and record what it did."""
    loaded = scenario(scenario_id)
    with tempfile.TemporaryDirectory(prefix="incimesh-eval-") as tmp:
        directory = data_dir or Path(tmp)
        earlier = run_before(directory, loaded, config)
        usage = Usage()
        runtime = start(eval_config(directory, config), loaded, callbacks=[usage])
        incident = settle(runtime, fire(runtime, loaded).id)
        result = record(runtime, incident, config)
    result.earlier_incidents = earlier
    result.model_calls, result.tokens = usage.calls, usage.tokens
    result.cost = round(usage.cost, 8)
    result.scenario = scenario_id
    return result


def record(runtime: Runtime, incident: Incident, config: Config) -> RunResult:
    events = runtime.store.events(incident.id)
    by_type: dict[str, list[Mapping[str, Any]]] = {}
    for event in events:
        by_type.setdefault(event.type, []).append(event.data)
    started = next(e.at for e in events if e.type == "investigation_started")
    diagnosed = next((e for e in events if e.type == "diagnosis"), None)
    failed = by_type.get("investigation_failed", [])
    result = RunResult.of(
        "",
        config,
        incident.investigation_status,
        tool_calls=[e["tool"] for e in by_type.get("tool_called", [])],
        rejected_tool_calls=[e["tool"] for e in by_type.get("tool_call_rejected", [])],
        rejected_proposals=[
            {"name": e["action"], "params": e["params"]}
            for e in by_type.get("proposal_rejected", [])
        ],
        retrieved=retrieved(runtime, by_type.get("tool_called", [])),
        error=failed[-1]["error"] if failed else None,
    )
    if diagnosed is not None:
        data = diagnosed.data
        result.root_cause = data["root_cause"]
        result.confidence = data["confidence"]
        result.explanation = data["explanation"]
        result.proposed_action = data["proposed_action"]
        result.latency_s = round((diagnosed.at - started).total_seconds(), 2)
    return result


def retrieved(runtime: Runtime, calls: list[Mapping[str, Any]]) -> list[str]:
    """The documents every memory search returned, in order, without repeats."""
    found: list[str] = []
    for call in calls:
        if call["tool"].startswith("search_") and not call["error"]:
            for doc in json.loads(runtime.blobs.get(call["blob_ref"])):
                found.append(document_id(doc["id"]))
    return list(dict.fromkeys(found))
