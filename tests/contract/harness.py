"""Contract test harness: every port's suite runs against each implementation registered here
and, for AWS, in `tests/contract/aws.py`.

To register an implementation, add a factory to IMPLEMENTATIONS under its port. A factory takes
pytest's tmp_path and returns a fresh instance, or a harness for ports whose effects can't be
seen through the port itself. A port with no implementation yet shows its suite as skipped.
"""

import sqlite3
import zlib
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from langchain_core.embeddings import Embeddings
from langchain_core.tools import BaseTool
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.sqlite import SqliteSaver

from incimesh.adapters.local.bm25 import MEMORY_SCHEMA, Bm25Retriever, tokens
from incimesh.adapters.local.embeddings import EmbeddingRetriever
from incimesh.adapters.local.files import FileBlobStore
from incimesh.adapters.local.inbox import InboxNotifier
from incimesh.adapters.local.simulator import (
    SERVICE_SCHEMA,
    Simulator,
    SqliteServiceStates,
    scenario_time,
)
from incimesh.adapters.local.sqlite import (
    Database,
    LocalScheduler,
    SqliteEventStore,
    SqliteLaunchQuota,
    SqliteSettingsStore,
)
from incimesh.app.composition import service_tools
from incimesh.app.config import load_sources
from incimesh.core.approvals import use_action_approval
from incimesh.core.models import ProposedAction
from incimesh.core.ports import (
    ActionAdapter,
    DeadLetters,
    EventStore,
    IntakeAdapter,
    Notifier,
    Scheduler,
)
from incimesh.core.scenario import ScenarioAlert, load_scenario
from incimesh.sources.sim_alertmanager import SimAlertmanager
from incimesh.sources.sim_legacy_monitor import SimLegacyMonitor
from incimesh.sources.sim_system import SIM_SCHEMA, SimSource, SqliteSimSystem

AT = datetime(2026, 11, 24, 14, 5, tzinfo=UTC)
ROOT = Path(__file__).resolve().parent.parent.parent


@dataclass
class DeadLettersHarness:
    dead_letters: DeadLetters
    queues: Sequence[str]
    """The queues' names, as `depths` reports them."""
    put: Callable[[str], None]
    """Puts a message in the named queue, as a failed job's last try would."""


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


@dataclass
class CheckpointerHarness:
    open: Callable[[], BaseCheckpointSaver[Any]]
    """Opens the checkpointer on the same storage, as a restarted process would."""


@dataclass
class ToolServerHarness:
    tools: list[BaseTool]
    """The checkout service's tools, running the bad-deploy-checkout scenario."""
    store: EventStore
    """Where approvals for the mutating tools are kept."""
    live_version: Callable[[], str | None]


def sqlite_event_store(tmp: Path) -> SqliteEventStore:
    return SqliteEventStore(Database(tmp / "incimesh.db"))


def sqlite_settings_store(tmp: Path) -> SqliteSettingsStore:
    return SqliteSettingsStore(Database(tmp / "incimesh.db"))


def sqlite_launch_quota(tmp: Path) -> SqliteLaunchQuota:
    return SqliteLaunchQuota(Database(tmp / "incimesh.db"))


def local_scheduler(tmp: Path) -> SchedulerHarness:
    scheduler = LocalScheduler(Database(tmp / "incimesh.db"))
    return SchedulerHarness(scheduler, scheduler.run_due)


def inbox_notifier(tmp: Path) -> NotifierHarness:
    store = sqlite_event_store(tmp)

    def pages() -> list[tuple[str, str | None]]:
        return [(e.incident_id, e.data["to"]) for e in store.events("inc-1") if e.type == "page"]

    return NotifierHarness(InboxNotifier(store), pages)


def simulated[S: SimSource](cls: type[S], tmp: Path) -> S:
    system = SqliteSimSystem(Database(tmp / "sim.db", SIM_SCHEMA), "source-1")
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


def file_blob_store(tmp: Path) -> FileBlobStore:
    return FileBlobStore(tmp / "blobs")


def bm25_retriever(tmp: Path) -> Bm25Retriever:
    return Bm25Retriever(Database(tmp / "memory.db", MEMORY_SCHEMA))


class WordEmbeddings(Embeddings):
    """A stub embedding model: each word hashes to a dimension, so similarity is word overlap.
    Tests never download or run a real one."""

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [self.embed_query(text) for text in texts]

    def embed_query(self, text: str) -> list[float]:
        vector = [0.0] * 1024
        for token in tokens(text):
            vector[zlib.crc32(token.encode()) % 1024] += 1.0
        return vector


class WordRelevance:
    """A stub relevance model: a text is relevant when it shares a word with the query."""

    def scores(self, query: str, texts: list[str]) -> list[float]:
        return [float(len(set(tokens(query)) & set(tokens(text)))) for text in texts]


def embedding_retriever(tmp: Path) -> EmbeddingRetriever:
    database = Database(tmp / "memory.db", MEMORY_SCHEMA)
    return EmbeddingRetriever(database, WordEmbeddings(), WordRelevance())


def sqlite_checkpointer(tmp: Path) -> CheckpointerHarness:
    def open_saver() -> BaseCheckpointSaver[Any]:
        return SqliteSaver(sqlite3.connect(tmp / "checkpoints.db", check_same_thread=False))

    return CheckpointerHarness(open_saver)


def local_tool_servers(tmp: Path) -> ToolServerHarness:
    store = sqlite_event_store(tmp)
    simulator = Simulator(
        SqliteServiceStates(Database(tmp / "sim.db", SERVICE_SCHEMA)), ROOT / "scenarios"
    )
    loaded = load_scenario(ROOT / "scenarios" / "bad-deploy-checkout.yaml")
    simulator.start(loaded, scenario_time(loaded))

    def check(incident_id: str, action: ProposedAction, approval_id: str) -> bool:
        return use_action_approval(store, approval_id, incident_id, action, AT)

    catalog = load_sources(ROOT / "config" / "local" / "sources.yaml")
    tools = service_tools(catalog, simulator, check)["checkout"]
    return ToolServerHarness(tools, store, lambda: simulator.state("checkout").live_version)


IMPLEMENTATIONS: dict[str, list[Callable[[Path], Any]]] = {
    "event_store": [sqlite_event_store],
    "settings_store": [sqlite_settings_store],
    "launch_quota": [sqlite_launch_quota],
    "dead_letters": [],  # locally a failed job is logged; there is no dead-letter queue
    "blob_store": [file_blob_store],
    "retriever": [bm25_retriever, embedding_retriever],
    "checkpointer": [sqlite_checkpointer],
    "tool_servers": [local_tool_servers],
    "scheduler": [local_scheduler],
    "notifier": [inbox_notifier],
    "intake": [sim_alertmanager_intake, sim_legacy_monitor_intake],
    "action_adapter": [sim_alertmanager_actions, sim_legacy_monitor_actions],
}
