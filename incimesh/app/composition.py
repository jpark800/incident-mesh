"""The composition root: the one place that reads configuration and picks implementations."""

import sqlite3
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from functools import cache
from typing import Any

from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.language_models import BaseChatModel
from langchain_core.tools import BaseTool
from langchain_ollama import ChatOllama
from langfuse.langchain import CallbackHandler
from langgraph.checkpoint.sqlite import SqliteSaver

from incimesh.adapters import openrouter
from incimesh.adapters.local.bm25 import MEMORY_SCHEMA, Bm25Retriever
from incimesh.adapters.local.embeddings import (
    EmbeddingRetriever,
    FastEmbedEmbeddings,
    FastEmbedRelevance,
)
from incimesh.adapters.local.files import FileBlobStore
from incimesh.adapters.local.inbox import InboxNotifier
from incimesh.adapters.local.scripted_model import ScriptedModel
from incimesh.adapters.local.simulator import SERVICE_SCHEMA, Simulator
from incimesh.adapters.local.sqlite import (
    Database,
    LocalScheduler,
    SqliteEventStore,
    SqliteSettingsStore,
)
from incimesh.adapters.mcp_tools import load_tools
from incimesh.app.config import Config, Service, SourceConfig, SourcesFile, load_sources
from incimesh.app.worker import Runner
from incimesh.core.approvals import use_action_approval, use_silence_approval
from incimesh.core.investigation import Investigator
from incimesh.core.lifecycle import Lifecycle
from incimesh.core.memory import resolution_document, runbook_chunks, seed_documents
from incimesh.core.models import (
    AlertAction,
    Diagnosis,
    Incident,
    ProposedAction,
    Resolution,
    utc_now,
)
from incimesh.core.outbox import deliver_pending
from incimesh.core.scenario import Scenario
from incimesh.mcp_servers import actions, deploys, logs, metrics
from incimesh.sources.sim_alertmanager import SimAlertmanager
from incimesh.sources.sim_legacy_monitor import SimLegacyMonitor
from incimesh.sources.sim_system import SIM_SCHEMA, SimSystem

SIMULATED_SOURCES = {"sim_alertmanager": SimAlertmanager, "sim_legacy_monitor": SimLegacyMonitor}

NO_SCRIPT = Diagnosis(
    summary="No scenario is running for this service",
    root_cause="unknown",
    explanation="The scripted model only knows the scenario running on the simulated service.",
    evidence=(),
    confidence="low",
    proposed_action=None,
)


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
    simulator: Simulator
    retriever: Bm25Retriever | EmbeddingRetriever
    blobs: FileBlobStore
    investigator: Investigator
    runner: Runner
    clock: Callable[[], datetime]

    def sim_for(self, scenario_source: str) -> SimAlertmanager | SimLegacyMonitor:
        """The simulated source that fires a scenario's alerts for this source ID."""
        for source in self.sources:
            if scenario_source in (source.id, source.simulates):
                return self.sims[source.id]
        raise KeyError(f"no source in {self.config.sources_file} fires {scenario_source} alerts")

    def load(self, scenario: Scenario) -> None:
        """Start the simulated service on the scenario, and add its memory fixtures to memory."""
        self.simulator.start(scenario)
        fixtures = scenario.fixtures
        if "runbooks" in fixtures:
            for chunk in runbook_chunks(
                fixtures["runbooks"].stem, fixtures["runbooks"].read_text()
            ):
                self.retriever.add(chunk)
        if "incidents" in fixtures:
            resolution = Resolution.from_markdown(fixtures["incidents"].read_text())
            self.retriever.add(resolution_document(resolution))

    def tick(self) -> None:
        """Run the jobs that are due, then deliver the outbox."""
        for job in self.scheduler.run_due(self.clock()):
            if "job" in job:
                self.runner.submit(job)
            else:
                self.lifecycle.on_timer(job)
        deliver_pending(self.store, self.sims, self.clock)

    def recover(self) -> None:
        """Carry on with investigations that a stopped process left running."""
        for incident in self.store.list_incidents(limit=200):
            if incident.investigation_status == "running":
                self.runner.submit({"job": "investigate", "incident_id": incident.id})


def build(
    config: Config,
    clock: Callable[[], datetime] = utc_now,
    callbacks: Sequence[BaseCallbackHandler] = (),
) -> Runtime:
    """The runtime for the configuration. `callbacks` are LangChain callbacks for every
    investigation, added to the tracer that `config.tracing` selects."""
    catalog = load_sources(config.sources_file)
    unavailable = {s.type for s in catalog.sources} - SIMULATED_SOURCES.keys()
    if unavailable:
        raise ValueError(f"the {config.profile} profile has no adapter for {sorted(unavailable)}")

    database = Database(config.data_dir / "incimesh.db")
    store = SqliteEventStore(database)
    settings = SqliteSettingsStore(database)
    scheduler = LocalScheduler(database)

    def investigation_job(job: Mapping[str, str]) -> None:
        scheduler.schedule(f"investigation:{job['incident_id']}", clock(), job)

    lifecycle = Lifecycle(
        store=store,
        settings=settings,
        scheduler=scheduler,
        notifier=InboxNotifier(store, clock),
        owners={name: service.owner for name, service in catalog.services.items()},
        clock=clock,
        grouping_window=config.grouping_window,
        auto_close=config.auto_close,
        investigation_jobs=investigation_job,
    )

    def approve_silence(action: AlertAction) -> bool:
        return use_silence_approval(store, action, clock())

    def approve_action(incident_id: str, action: ProposedAction, approval_id: str) -> bool:
        return use_action_approval(store, approval_id, incident_id, action, clock())

    sim_database = Database(config.data_dir / "sim.db", SIM_SCHEMA + SERVICE_SCHEMA)
    sims: dict[str, SimAlertmanager | SimLegacyMonitor] = {}
    for source in catalog.sources:
        sim = SIMULATED_SOURCES[source.type](
            source.id, SimSystem(sim_database, source.id), approve_silence, clock
        )
        if isinstance(sim, SimLegacyMonitor):
            sim.on_notify = notify_intake(lifecycle, sim)
        sims[source.id] = sim

    simulator = Simulator(sim_database)
    tools = service_tools(catalog, simulator, approve_action)
    retriever = memory(config)
    retriever.load(seed_documents(config.memory_dir))
    blobs = FileBlobStore(config.data_dir / "blobs")

    def scripted(incident: Incident) -> BaseChatModel:
        scenario = simulator.scenario(incident.service)
        return (
            ScriptedModel.for_scenario(scenario) if scenario else ScriptedModel(diagnosis=NO_SCRIPT)
        )

    model = scripted if config.model == "scripted" else constant(chat_model(config))

    checkpoints = sqlite3.connect(config.data_dir / "checkpoints.db", check_same_thread=False)
    investigator = Investigator(
        store=store,
        lifecycle=lifecycle,
        retriever=retriever,
        blobs=blobs,
        tools=lambda service: tools.get(service, []),
        model=model,
        checkpointer=SqliteSaver(checkpoints),
        clock=clock,
        callbacks=[*tracers(config), *callbacks],
    )
    return Runtime(
        config=config,
        sources=catalog.sources,
        services=catalog.services,
        store=store,
        settings=settings,
        scheduler=scheduler,
        lifecycle=lifecycle,
        sims=sims,
        simulator=simulator,
        retriever=retriever,
        blobs=blobs,
        investigator=investigator,
        runner=Runner(investigator.handle, config.investigation_workers),
        clock=clock,
    )


def memory(config: Config) -> Bm25Retriever | EmbeddingRetriever:
    database = Database(config.data_dir / "memory.db", MEMORY_SCHEMA)
    if config.retriever == "embeddings":
        return EmbeddingRetriever(
            database,
            embedding_model(config.embedding_model),
            relevance_model(config.relevance_model),
        )
    return Bm25Retriever(database)


@cache
def embedding_model(name: str) -> FastEmbedEmbeddings:
    """One per process: loading the model takes seconds."""
    return FastEmbedEmbeddings(name)


@cache
def relevance_model(name: str) -> FastEmbedRelevance:
    """One per process, like the embedding model."""
    return FastEmbedRelevance(name)


def chat_model(config: Config) -> BaseChatModel:
    """A real model: `openrouter:<model ID>` or `ollama:<model>`."""
    provider, name = config.model.split(":", 1)
    if provider == "openrouter":
        return openrouter.chat_model(name, config.reasoning_effort, config.model_provider)
    return ChatOllama(model=name, reasoning=config.reasoning_effort)


def constant(chat: BaseChatModel) -> Callable[[Incident], BaseChatModel]:
    return lambda _: chat


def tracers(config: Config) -> list[BaseCallbackHandler]:
    if config.tracing == "langfuse":
        return [CallbackHandler()]
    return []


def service_tools(
    catalog: SourcesFile, simulator: Simulator, check: actions.ApprovalCheck
) -> dict[str, list[BaseTool]]:
    """Each service's MCP tools, from the servers its catalog entry names, namespaced by source."""
    servers: dict[str, Callable[[], Any]] = {
        "metrics": lambda: metrics.server(simulator),
        "logs": lambda: logs.server(simulator),
        "deploys": lambda: deploys.server(simulator),
        "actions": lambda: actions.server(simulator, check),
    }
    loaded: dict[tuple[str, str], list[BaseTool]] = {}
    tools: dict[str, list[BaseTool]] = {}
    for name, service in catalog.services.items():
        tools[name] = []
        wanted = {
            "metrics": service.metrics,
            "logs": service.logs,
            "deploys": service.deploys,
            "actions": service.actions,
        }
        for kind, namespaces in wanted.items():
            for namespace in namespaces:
                if (namespace, kind) not in loaded:
                    loaded[namespace, kind] = load_tools(namespace, servers[kind]())
                tools[name] += loaded[namespace, kind]
    return tools


def notify_intake(
    lifecycle: Lifecycle, sim: SimLegacyMonitor
) -> Callable[[Mapping[str, Any]], None]:
    def receive(payload: Mapping[str, Any]) -> None:
        for event in sim.to_events(payload):
            lifecycle.receive(event)

    return receive
