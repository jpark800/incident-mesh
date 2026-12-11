"""The composition root: the one place that reads configuration and picks implementations."""

import importlib
import json
import logging
import sqlite3
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from functools import cache
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, Protocol, cast

import boto3
import httpx
from langchain_aws import BedrockEmbeddings, ChatBedrockConverse
from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.embeddings import Embeddings
from langchain_core.language_models import BaseChatModel
from langchain_core.tools import BaseTool
from langchain_ollama import ChatOllama
from langfuse.langchain import CallbackHandler
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.sqlite import SqliteSaver
from mcp.server.mcpserver import MCPServer
from mcp.types import Tool
from slack_sdk import WebClient

from incimesh.adapters import openrouter
from incimesh.adapters.aws.demo import DemoClients, DemoEnvironment, DemoPaused, DemoService
from incimesh.adapters.aws.dynamodb import (
    DynamoEventStore,
    DynamoLaunchQuota,
    DynamoSettingsStore,
    Table,
)
from incimesh.adapters.aws.gateway import gateway, gateway_tools
from incimesh.adapters.aws.jobs import EventBridgeScheduler, JobQueue, SqsDeadLetters
from incimesh.adapters.aws.s3 import S3BlobStore
from incimesh.adapters.aws.sim import DynamoServiceStates, DynamoSimSystem
from incimesh.adapters.aws.vectors import S3VectorsRetriever
from incimesh.adapters.local.bm25 import MEMORY_SCHEMA, Bm25Retriever
from incimesh.adapters.local.embeddings import (
    EmbeddingRetriever,
    FastEmbedEmbeddings,
    FastEmbedRelevance,
)
from incimesh.adapters.local.files import FileBlobStore
from incimesh.adapters.local.inbox import InboxNotifier
from incimesh.adapters.local.scripted_model import ScriptedModel
from incimesh.adapters.local.simulator import (
    SERVICE_SCHEMA,
    Simulator,
    SqliteServiceStates,
)
from incimesh.adapters.local.sqlite import (
    Database,
    LocalScheduler,
    SqliteEventStore,
    SqliteLaunchQuota,
    SqliteSettingsStore,
)
from incimesh.adapters.mcp_tools import Server, list_tools, load_tools
from incimesh.adapters.openrouter.embeddings import OpenRouterEmbeddings
from incimesh.adapters.slack import SlackNotifier, click
from incimesh.app.config import (
    AwsResources,
    Config,
    Service,
    SourceConfig,
    SourcesFile,
    load_sources,
)
from incimesh.app.langfuse_address import require_local_langfuse
from incimesh.app.worker import Runner
from incimesh.core.approvals import use_action_approval, use_silence_approval
from incimesh.core.investigation import Investigator
from incimesh.core.lifecycle import Lifecycle
from incimesh.core.memory import resolution_document, runbook_chunks, seed_documents
from incimesh.core.models import (
    Actor,
    AlertAction,
    AlertEvent,
    Diagnosis,
    Incident,
    IncidentDecision,
    Principal,
    ProposedAction,
    Resolution,
    RosterEntry,
    new_id,
    utc_now,
)
from incimesh.core.outbox import deliver, deliver_pending
from incimesh.core.ports import (
    BlobStore,
    DeadLetters,
    EventStore,
    LaunchQuota,
    Notifier,
    Retriever,
    Scheduler,
    SettingsStore,
)
from incimesh.core.scenario import Scenario, ScenarioAlert, load_scenario
from incimesh.core.tools import ToolRegistry, bare_name
from incimesh.mcp_servers import actions, deploys, logs, metrics
from incimesh.sources.cloudwatch import CloudWatchSource
from incimesh.sources.sim_alertmanager import SimAlertmanager
from incimesh.sources.sim_legacy_monitor import SimLegacyMonitor
from incimesh.sources.sim_legacy_monitor.remote import Endpoint, LegacyMonitorApi
from incimesh.sources.sim_system import SIM_SCHEMA, SimSystem, SqliteSimSystem

if TYPE_CHECKING:
    from types_boto3_cloudwatch.client import CloudWatchClient
    from types_boto3_dynamodb.client import DynamoDBClient
    from types_boto3_s3.client import S3Client
    from types_boto3_s3vectors.client import S3VectorsClient
    from types_boto3_scheduler.client import EventBridgeSchedulerClient
    from types_boto3_sqs.client import SQSClient
    from types_boto3_ssm.client import SSMClient

SIMULATED_SOURCES = {"sim_alertmanager": SimAlertmanager, "sim_legacy_monitor": SimLegacyMonitor}
AWS_SOURCES = {"cloudwatch", "sim_legacy_monitor_api"}
"""Sources only the AWS profile can run, since they call AWS."""
Source = SimAlertmanager | SimLegacyMonitor | CloudWatchSource | LegacyMonitorApi

logger = logging.getLogger(__name__)

LATE_ALERT = timedelta(minutes=10)
"""How late a scenario's later alert may still fire. One that comes later, such as a jobs-queue
retry 16 minutes on, would open an incident for a launch that is over, so it is dropped (#151)."""

ServerKind = Literal["metrics", "logs", "deploys", "actions"]
"""The kinds of tool server: what a service's catalog entry names namespaces for."""

Webhook = Callable[[str, Mapping[str, Any]], list[tuple[AlertEvent, Incident | None]]]
"""A source's webhook, by source ID: the incident each of its alerts opened or joined, or None for
a duplicate."""
Job = Mapping[str, str]


class ServiceBackend(Protocol):
    """Where scenarios run, and what the telemetry and action tools read and change: the local
    simulator, or the demo service on AWS (#134)."""

    def start(self, scenario: Scenario, at: datetime) -> None: ...

    def scenario(self, service: str) -> Scenario | None: ...

    def started_at(self, service: str) -> datetime | None: ...

    def metrics(self, service: str, metric: str) -> list[dict[str, Any]]: ...

    def logs(self, service: str) -> list[dict[str, Any]]: ...

    def deploys(self, service: str) -> list[dict[str, Any]]: ...

    def rollback(self, service: str, to_version: str) -> str: ...

    def toggle_flag(self, service: str, flag: str, enabled: bool) -> str: ...

    def set_concurrency(self, service: str, limit: int) -> str: ...


NO_SCRIPT = Diagnosis(
    summary="No scenario is running for this service",
    root_cause="unknown",
    explanation="The scripted model only knows the scenario running on the simulated service.",
    evidence=(),
    confidence="low",
    proposed_action=None,
)


@dataclass(frozen=True)
class Notifiers:
    """Every destination, in order: the inbox first, so each page is in the event log before
    Slack is asked to show it."""

    destinations: tuple[Notifier, ...]

    def page(self, incident: Incident, person: RosterEntry | None) -> None:
        for destination in self.destinations:
            destination.page(incident, person)

    def incident_changed(self, incident: Incident) -> None:
        for destination in self.destinations:
            destination.incident_changed(incident)


@dataclass(frozen=True)
class Runtime:
    config: Config
    sources: tuple[SourceConfig, ...]
    services: dict[str, Service]
    store: EventStore
    settings: SettingsStore
    quota: LaunchQuota
    """Counts launches against the daily limits (#143)."""
    scheduler: Scheduler
    due: Callable[[datetime], list[dict[str, str]]]
    """Removes and returns the scheduled jobs due by a time, for the local worker to run. On AWS,
    EventBridge Scheduler sends them to the jobs queue instead."""
    lifecycle: Lifecycle
    sims: dict[str, Source]
    simulator: ServiceBackend
    retriever: Retriever
    blobs: BlobStore
    investigator: Investigator
    runner: Runner
    clock: Callable[[], datetime]
    slack: SlackNotifier | None
    dead_letters: DeadLetters | None
    receive_webhook: Webhook
    """Intake: a source's webhook payload, turned into alerts and received."""
    send_webhook: Webhook
    """How the simulated sources send their webhooks: straight to intake locally, and over HTTP to
    the intake webhook on AWS."""
    enqueue: Callable[[Job], None]
    """Runs a job soon, in the background: in the worker loop locally, from the jobs queue on
    AWS."""
    launch_later: bool = False
    """Whether launching a scenario is a job. On the demo service it takes longer than an API
    request may, and its incident opens when the alarm's notification arrives."""

    def paused(self) -> bool:
        """Whether scenarios can't launch, since the demo environment is down (#134)."""
        return isinstance(self.simulator, DemoService) and self.simulator.environment() is None

    def sim_for(self, scenario_source: str) -> Source:
        """The simulated source that fires a scenario's alerts for this source ID."""
        for source in self.sources:
            if scenario_source in (source.id, source.simulates):
                return self.sims[source.id]
        raise KeyError(f"no source in {self.config.sources_file} fires {scenario_source} alerts")

    def simulated(self, scenario_source: str) -> SimAlertmanager | SimLegacyMonitor:
        """The simulated source that fires a scenario's alerts for this source ID, for code that
        fires them itself, such as the evals."""
        source = self.sim_for(scenario_source)
        if isinstance(source, CloudWatchSource | LegacyMonitorApi):
            raise TypeError(f"{source.source_id} runs outside IncidentMesh, so it fires itself")
        return source

    def load(self, scenario: Scenario) -> None:
        """Start the simulated service on the scenario, and add its memory fixtures to memory."""
        self.simulator.start(scenario, self.clock())
        fixtures = scenario.fixtures
        if "runbooks" in fixtures:
            for chunk in runbook_chunks(
                fixtures["runbooks"].stem, fixtures["runbooks"].read_text()
            ):
                self.retriever.add(chunk)
        if "incidents" in fixtures:
            resolution = Resolution.from_markdown(fixtures["incidents"].read_text())
            self.retriever.add(resolution_document(resolution))

    def launch(self, scenario: Scenario) -> list[Incident]:
        """Start the scenario and fire its first alerts, returning the incidents they opened or
        joined. Later alerts are scheduled after their delay, so they fire after a restart too.
        With `launch_later`, this queues the launch and returns no incidents."""
        if self.launch_later:
            self.enqueue({"launch": scenario.id})
            return []
        self.load(scenario)
        first = min(alert.delay_seconds for alert in scenario.alerts)
        incidents: list[Incident] = []
        for index, alert in enumerate(scenario.alerts):
            if alert.delay_seconds == first:
                incidents += [i for _, i in self.fire_alert(scenario, alert) if i is not None]
            else:
                due = self.clock() + timedelta(seconds=alert.delay_seconds - first)
                self.scheduler.schedule(
                    f"scenario:{scenario.id}:{index}",
                    due,
                    {"scenario": scenario.id, "alert": str(index), "due": due.isoformat()},
                )
        return incidents

    def fire_alert(
        self, scenario: Scenario, alert: ScenarioAlert
    ) -> list[tuple[AlertEvent, Incident | None]]:
        """Fire one of the scenario's alerts through its source, into intake. Each event comes with
        the incident it opened or joined, or None for a duplicate."""
        source = self.sim_for(alert.source)
        payload = source.fire(alert, scenario.service, self.clock())
        if payload is None:  # a real source notifies intake itself
            return []
        return self.send_webhook(source.source_id, payload)

    def run_job(self, job: Job) -> None:
        """Run a job: an investigation step, a Slack click, a scenario's later alert, or a timer:
        an escalation check or the stuck-run sweeper's check."""
        if "job" in job:
            self.runner.submit(job)
        elif "slack_action" in job:
            user = job["slack_user"]
            refused = self.slack_click(user, job["slack_action"], job["incident_id"])
            if refused is not None and self.slack is not None:
                self.slack.client.chat_postEphemeral(
                    channel=job["slack_channel"], user=user, text=refused
                )
        elif "launch" in job:
            scenario = load_scenario(self.config.scenarios_dir / f"{job['launch']}.yaml")
            try:
                replace(self, launch_later=False).launch(scenario)
            except DemoPaused:
                logger.warning("Dropped the launch of %s: the demo environment is paused", job)
        elif "scenario" in job:
            late = self.clock() - datetime.fromisoformat(job["due"]) if "due" in job else None
            if late is not None and late > LATE_ALERT:
                logger.warning("Dropped %s: it came %s after it was due", dict(job), late)
                return
            scenario = load_scenario(self.config.scenarios_dir / f"{job['scenario']}.yaml")
            self.fire_alert(scenario, scenario.alerts[int(job["alert"])])
        elif "watchdog" in job:
            self.lifecycle.on_watchdog(job)
        else:
            self.lifecycle.on_timer(job)

    def tick(self) -> None:
        """Run the jobs that are due, then deliver the outbox. Each incident whose sources
        reported a result is announced as changed, so Slack shows each source's status."""
        for job in self.due(self.clock()):
            self.run_job(job)
        delivered = deliver_pending(self.store, self.sims, self.clock)
        for incident_id in dict.fromkeys(action.incident_id for action in delivered):
            self._changed(incident_id)

    def deliver(self, action: AlertAction) -> None:
        """Deliver one outbox action, as the action adapters on AWS do for each new one."""
        deliver(self.store, self.sims, action, self.clock)
        self._changed(action.incident_id)

    def _changed(self, incident_id: str) -> None:
        incident = self.store.get_incident(incident_id)
        if incident is not None:
            self.lifecycle.notifier.incident_changed(incident)

    def decide(self, incident_id: str, decision: IncidentDecision, actor: str) -> Incident:
        """A person's decision on an incident, from the dashboard or Slack."""
        lifecycle = self.lifecycle
        person = Actor(type="human", id=actor)
        match decision:
            case "acknowledge":
                return lifecycle.acknowledge(incident_id, person)
            case "approve":
                return lifecycle.approve(incident_id, Principal(type="human", id=actor))[0]
            case "escalate":
                return lifecycle.escalate(incident_id, person)
            case "resolve":
                return lifecycle.resolve(incident_id, person)

    def slack_click(self, user_id: str, action_id: str, incident_id: str) -> str | None:
        """A Slack button click, carried out only for a roster member."""
        return click(self.decide, self.settings.load().roster, user_id, action_id, incident_id)

    def recover(self) -> None:
        """Carry on with investigations that a stopped process left running."""
        for incident in self.store.list_incidents(limit=200):
            if incident.investigation_status == "running":
                self.runner.submit({"job": "investigate", "incident_id": incident.id})


@dataclass(frozen=True)
class Parts:
    """What differs between the profiles: where state is kept, and how jobs run."""

    store: EventStore
    settings: SettingsStore
    quota: LaunchQuota
    scheduler: Scheduler
    due: Callable[[datetime], list[dict[str, str]]]
    investigation_jobs: Callable[[Job], None]
    enqueue: Callable[[Job], None]
    sim_system: Callable[[str], SimSystem]
    retriever: Retriever
    blobs: BlobStore
    checkpointer: BaseCheckpointSaver[Any]
    services: Callable[[Path], ServiceBackend]
    """The service backend, given the scenarios directory."""
    cloudwatch: "CloudWatchClient | None" = None
    legacy_monitor: Callable[[], Endpoint | None] | None = None
    """Where the legacy monitor's API is, on AWS, while the demo environment is up (#140)."""
    dead_letters: DeadLetters | None = None
    """The dead-letter queues, on AWS (#145). Locally a failed job is logged."""
    launch_later: bool = False


def local_parts(config: Config, clock: Callable[[], datetime]) -> Parts:
    """SQLite and files under `config.data_dir`, with the seed memory loaded from its files."""
    database = Database(config.data_dir / "incimesh.db")
    scheduler = LocalScheduler(database)
    sim_database = Database(config.data_dir / "sim.db", SIM_SCHEMA + SERVICE_SCHEMA)
    retriever = memory(config)
    retriever.replace_seed(seed_documents(config.memory_dir))
    checkpoints = sqlite3.connect(config.data_dir / "checkpoints.db", check_same_thread=False)

    def investigation_job(job: Job) -> None:
        scheduler.schedule(f"investigation:{job['incident_id']}", clock(), job)

    def enqueue(job: Job) -> None:
        scheduler.schedule(new_id("job"), clock(), job)

    return Parts(
        store=SqliteEventStore(database),
        settings=SqliteSettingsStore(database),
        quota=SqliteLaunchQuota(database),
        scheduler=scheduler,
        due=scheduler.run_due,
        investigation_jobs=investigation_job,
        enqueue=enqueue,
        sim_system=lambda source_id: SqliteSimSystem(sim_database, source_id),
        retriever=retriever,
        blobs=FileBlobStore(config.data_dir / "blobs"),
        checkpointer=SqliteSaver(checkpoints),
        services=lambda scenarios: Simulator(SqliteServiceStates(sim_database), scenarios),
    )


def aws_services(session: boto3.Session, aws: AwsResources, scenarios: Path) -> ServiceBackend:
    """The demo service once the demo environment is configured (#134); until then, as in phase
    5, the simulator, with its state in DynamoDB."""
    sim_table = Table(session.client("dynamodb"), aws.sim_table)
    if aws.demo_parameter is None:
        return Simulator(DynamoServiceStates(sim_table), scenarios)
    ssm: SSMClient = session.client("ssm")
    clients = DemoClients(
        lambdas=session.client("lambda"),
        ssm=ssm,
        cloudwatch=session.client("cloudwatch"),
        logs=session.client("logs"),
        s3=session.client("s3"),
        scheduler=session.client("scheduler"),
    )
    return DemoService(
        clients,
        sim_table,
        scenarios,
        demo_environment(ssm, aws.demo_parameter),
        aws.schedule_group,
    )


def aws_tool_servers(config: Config, aws: AwsResources) -> dict[ServerKind, MCPServer[Any]]:
    """What the Gateway's tools Lambda serves (#138): the tool servers around the demo service,
    with each action's approval checked against the event store, by the tool itself."""
    session = boto3.Session(region_name=aws.region)
    store = DynamoEventStore(Table(session.client("dynamodb"), aws.table))

    def check(incident_id: str, action: ProposedAction, approval_id: str) -> bool:
        return use_action_approval(store, approval_id, incident_id, action, utc_now())

    return tool_servers(aws_services(session, aws, config.scenarios_dir), check)


def aws_parts(config: Config, aws: AwsResources) -> Parts:
    """DynamoDB, S3, S3 Vectors, SQS and EventBridge Scheduler. The seed memory is loaded into
    S3 Vectors once, by `incimesh seed-memory` at deploy time, not by each process."""
    session = boto3.Session(region_name=aws.region)
    dynamodb: DynamoDBClient = session.client("dynamodb")
    s3: S3Client = session.client("s3")
    vectors: S3VectorsClient = session.client("s3vectors")
    schedules: EventBridgeSchedulerClient = session.client("scheduler")
    sqs: SQSClient = session.client("sqs")
    cloudwatch: CloudWatchClient = session.client("cloudwatch")
    table, sim_table = Table(dynamodb, aws.table), Table(dynamodb, aws.sim_table)
    queue = JobQueue(sqs, aws.jobs_queue_url)

    def investigation_job(job: Job) -> None:
        queue.send(job, f"investigation-{job['incident_id']}")

    def enqueue(job: Job) -> None:
        queue.send(job, f"job-{job.get('incident_id', 'none')}")

    retriever = S3VectorsRetriever(
        vectors,
        aws.vector_bucket,
        aws.vector_index,
        hosted_embeddings(config),
        lambda: relevance_model(config.relevance_model),
    )
    # langgraph-checkpoint-aws has no type information, so it is loaded as fastembed is.
    saver = importlib.import_module("langgraph_checkpoint_aws").DynamoDBSaver
    checkpointer: BaseCheckpointSaver[Any] = saver(
        table_name=aws.checkpoint_table,
        session=session,
        s3_offload_config={"bucket_name": aws.bucket, "key_prefix": "checkpoints"},
        consistent_read=True,
    )

    def services(scenarios: Path) -> ServiceBackend:
        return aws_services(session, aws, scenarios)

    ssm: SSMClient = session.client("ssm")
    environment = None if aws.demo_parameter is None else demo_environment(ssm, aws.demo_parameter)

    return Parts(
        store=DynamoEventStore(table),
        settings=DynamoSettingsStore(table),
        quota=DynamoLaunchQuota(table),
        scheduler=EventBridgeScheduler(
            schedules,
            aws.schedule_group,
            aws.jobs_queue_arn,
            aws.scheduler_role_arn,
            aws.timers_dead_letter_arn,
        ),
        due=lambda _: [],
        investigation_jobs=investigation_job,
        enqueue=enqueue,
        sim_system=lambda source_id: DynamoSimSystem(sim_table, source_id),
        retriever=retriever,
        blobs=S3BlobStore(s3, aws.bucket),
        checkpointer=checkpointer,
        services=services,
        cloudwatch=cloudwatch,
        legacy_monitor=None if environment is None else legacy_monitor(ssm, environment),
        dead_letters=SqsDeadLetters(sqs, aws.dead_letter_queues)
        if aws.dead_letter_queues
        else None,
        launch_later=aws.demo_parameter is not None,
    )


def build(
    config: Config,
    clock: Callable[[], datetime] = utc_now,
    callbacks: Sequence[BaseCallbackHandler] = (),
) -> Runtime:
    """The runtime for the configuration. `callbacks` are LangChain callbacks for every
    investigation, added to the tracer that `config.tracing` selects."""
    catalog = load_sources(config.sources_file)
    runnable = set(SIMULATED_SOURCES) | (AWS_SOURCES if config.profile == "aws" else set[str]())
    unavailable = {s.type for s in catalog.sources} - runnable
    if unavailable:
        raise ValueError(f"the {config.profile} profile has no adapter for {sorted(unavailable)}")
    if config.profile == "aws":
        if config.aws is None:
            raise ValueError("the aws profile needs its resources, from INCIMESH_AWS_*")
        parts = aws_parts(config, config.aws)
    else:
        parts = local_parts(config, clock)
    store = parts.store

    slack = slack_notifier(config, store, clock)
    inbox = InboxNotifier(store, clock)
    lifecycle = Lifecycle(
        store=store,
        settings=parts.settings,
        scheduler=parts.scheduler,
        notifier=inbox if slack is None else Notifiers((inbox, slack)),
        owners={name: service.owner for name, service in catalog.services.items()},
        clock=clock,
        grouping_window=config.grouping_window,
        auto_close=config.auto_close,
        stuck_after=config.stuck_after,
        investigation_jobs=parts.investigation_jobs,
    )

    def approve_silence(action: AlertAction) -> bool:
        return use_silence_approval(store, action, clock())

    def approve_action(incident_id: str, action: ProposedAction, approval_id: str) -> bool:
        return use_action_approval(store, approval_id, incident_id, action, clock())

    def source(config: SourceConfig) -> Source:
        system = parts.sim_system(config.id)
        if config.type == "cloudwatch":
            if parts.cloudwatch is None:
                raise ValueError("a CloudWatch source needs the AWS profile")
            extra = config.model_extra or {}
            return CloudWatchSource(
                config.id,
                system,
                parts.cloudwatch,
                str(extra.get("alarm_prefix", "")),
                approve_silence,
                clock,
                settle=timedelta(seconds=float(extra.get("settle_seconds", 0))),
            )
        if config.type == "sim_legacy_monitor_api":
            if parts.legacy_monitor is None:
                raise ValueError("the legacy monitor's API needs the AWS demo environment")
            return LegacyMonitorApi(config.id, system, parts.legacy_monitor, approve_silence, clock)
        return SIMULATED_SOURCES[config.type](config.id, system, approve_silence, clock)

    sims = {config.id: source(config) for config in catalog.sources}
    receive = intake(sims, lifecycle)
    intake_url = config.aws.intake_url if config.aws else None
    send = receive if intake_url is None else http_intake(config, intake_url, store)
    for sim in sims.values():
        if isinstance(sim, SimLegacyMonitor):
            sim.on_notify = notify(send, sim.source_id)

    simulator = parts.services(config.scenarios_dir)
    tools = tool_source(config, catalog, simulator, approve_action)

    def scripted(incident: Incident) -> BaseChatModel:
        scenario = simulator.scenario(incident.service)
        return (
            ScriptedModel.for_scenario(scenario) if scenario else ScriptedModel(diagnosis=NO_SCRIPT)
        )

    model = scripted if config.model == "scripted" else constant(chat_model(config))
    investigator = Investigator(
        store=store,
        lifecycle=lifecycle,
        retriever=parts.retriever,
        blobs=parts.blobs,
        tools=lambda service: tools().get(service, []),
        model=model,
        checkpointer=parts.checkpointer,
        clock=clock,
        callbacks=[*tracers(config), *callbacks],
        verify_delay=config.verify_delay,
    )
    return Runtime(
        config=config,
        sources=catalog.sources,
        services=catalog.services,
        store=store,
        settings=parts.settings,
        quota=parts.quota,
        scheduler=parts.scheduler,
        due=parts.due,
        lifecycle=lifecycle,
        sims=sims,
        simulator=simulator,
        retriever=parts.retriever,
        blobs=parts.blobs,
        investigator=investigator,
        runner=Runner(investigator.handle, config.investigation_workers),
        clock=clock,
        slack=slack,
        dead_letters=parts.dead_letters,
        receive_webhook=receive,
        send_webhook=send,
        enqueue=parts.enqueue,
        launch_later=parts.launch_later,
    )


def slack_notifier(
    config: Config, store: EventStore, clock: Callable[[], datetime]
) -> SlackNotifier | None:
    """Slack, when its bot token and channel are set, with Socket Mode's app token locally or the
    signing secret for HTTP interactivity on AWS."""
    clicks = config.slack_app_token if config.aws is None else config.slack_signing_secret
    if not (config.slack_bot_token and config.slack_channel and clicks):
        return None
    client = WebClient(token=config.slack_bot_token.get_secret_value())
    return SlackNotifier(client, config.slack_channel, store, clock)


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
    """A real model: `openrouter:<model ID>`, `bedrock:<model ID>` or `ollama:<model>`."""
    provider, name = config.model.split(":", 1)
    if provider == "openrouter":
        return openrouter.chat_model(
            name, config.reasoning_effort, config.model_provider, config.openrouter_api_key
        )
    if provider == "bedrock":
        effort = config.reasoning_effort
        return ChatBedrockConverse(
            model=name,
            region_name=config.aws.region if config.aws else None,
            additional_model_request_fields={"reasoning_effort": effort} if effort else None,
        )
    return ChatOllama(model=name, reasoning=config.reasoning_effort)


def hosted_embeddings(config: Config) -> Embeddings:
    """`openrouter:<model ID>` or `bedrock:<model ID>`, at 1,024 dimensions."""
    provider, name = config.embedding_model.split(":", 1)
    if provider == "openrouter":
        if config.openrouter_api_key is None or config.embedding_provider is None:
            raise ValueError("OpenRouter embeddings need the OpenRouter key and a provider")
        key = config.openrouter_api_key.get_secret_value()
        return OpenRouterEmbeddings(name, key, config.embedding_provider)
    return BedrockEmbeddings(
        model_id=name,
        region_name=config.aws.region if config.aws else None,
        model_kwargs={"dimensions": 1024, "normalize": True},
    )


def constant(chat: BaseChatModel) -> Callable[[Incident], BaseChatModel]:
    return lambda _: chat


def tracers(config: Config) -> list[BaseCallbackHandler]:
    if config.tracing == "langfuse":
        require_local_langfuse()  # traces stay on this machine (#155)
        return [CallbackHandler()]
    return []


def tool_servers(
    backend: ServiceBackend, check: actions.ApprovalCheck
) -> dict[ServerKind, MCPServer[Any]]:
    """The MCP servers for each kind of tool, around a backend: the local simulator, or on AWS
    the demo service, behind the Gateway's tools Lambda (#138)."""
    return {
        "metrics": metrics.server(backend),
        "logs": logs.server(backend),
        "deploys": deploys.server(backend),
        "actions": actions.server(backend, check),
    }


def listed_tools() -> dict[ServerKind, list[Tool]]:
    """Each kind's tools as its server lists them. Listing reaches neither the backend nor the
    approval check, so neither is real."""

    def refuse(incident_id: str, action: ProposedAction, approval_id: str) -> bool:
        return False

    servers = tool_servers(cast(ServiceBackend, object()), refuse)
    return {kind: list_tools(server) for kind, server in servers.items()}


def tool_kinds() -> dict[str, ServerKind]:
    """Each tool's kind, by its name."""
    return {tool.name: kind for kind, tools in listed_tools().items() for tool in tools}


def wanted(service: Service) -> dict[ServerKind, list[str]]:
    """The namespaces whose tools of each kind the service's catalog entry names."""
    return {
        "metrics": list(service.metrics),
        "logs": list(service.logs),
        "deploys": list(service.deploys),
        "actions": list(service.actions),
    }


def catalog_tools(
    catalog: SourcesFile, load: Callable[[str, ServerKind], list[BaseTool]]
) -> dict[str, list[BaseTool]]:
    """Each service's tools, of each kind from each namespace its catalog entry names."""
    loaded: dict[tuple[str, ServerKind], list[BaseTool]] = {}
    tools: dict[str, list[BaseTool]] = {}
    for name, service in catalog.services.items():
        tools[name] = []
        for kind, namespaces in wanted(service).items():
            for namespace in namespaces:
                if (namespace, kind) not in loaded:
                    loaded[namespace, kind] = load(namespace, kind)
                tools[name] += loaded[namespace, kind]
    return tools


def service_tools(
    catalog: SourcesFile, simulator: ServiceBackend, check: actions.ApprovalCheck
) -> dict[str, list[BaseTool]]:
    """Each service's MCP tools from in-process servers, namespaced by source."""
    servers = tool_servers(simulator, check)
    return catalog_tools(catalog, lambda namespace, kind: load_tools(namespace, servers[kind]))


def tool_source(
    config: Config, catalog: SourcesFile, simulator: ServiceBackend, check: actions.ApprovalCheck
) -> Callable[[], dict[str, list[BaseTool]]]:
    """Each service's tools: through the Gateway when the AWS profile names one (#138), listed on
    first use, since only the agent's process calls tools; otherwise from in-process servers."""
    aws = config.aws
    if aws is None or aws.gateway_url is None:
        loaded = service_tools(catalog, simulator, check)
        return lambda: loaded
    connection = gateway(aws.gateway_url, boto3.Session(region_name=aws.region), aws.region)
    return cache(lambda: gateway_service_tools(catalog, connection))


def gateway_service_tools(catalog: SourcesFile, server: Server) -> dict[str, list[BaseTool]]:
    """Each service's MCP tools through AgentCore Gateway, where each namespace is a target with
    the tools `gateway_targets` lists for it (#138)."""
    found = gateway_tools(server)
    kinds = tool_kinds()
    return catalog_tools(
        catalog,
        lambda namespace, kind: [
            tool for tool in found.get(namespace, []) if kinds.get(bare_name(tool.name)) == kind
        ],
    )


def gateway_property(schema: Mapping[str, Any]) -> dict[str, Any]:
    """A tool parameter as a Gateway target declares it: one type, so an optional parameter has
    its type without the null, and its default in the description."""
    types = [schema] if "type" in schema else schema["anyOf"]
    found: dict[str, Any] = {"type": next(t["type"] for t in types if t["type"] != "null")}
    if schema.get("default") is not None:
        found["description"] = f"Default: {json.dumps(schema['default'])}."
    return found


def gateway_targets(catalog: SourcesFile) -> dict[str, list[dict[str, Any]]]:
    """The Gateway's targets: one per namespace the catalog names, with the definitions of the
    tools it serves, as the agent stack makes them. `mutating` comes from the tool registry, so
    AgentCore Policy treats the tools as the core does (#139)."""
    registry = ToolRegistry()
    listed = listed_tools()
    targets: dict[str, dict[str, dict[str, Any]]] = {}
    for service in catalog.services.values():
        for kind, namespaces in wanted(service).items():
            for namespace in namespaces:
                for tool in listed[kind]:
                    schema = tool.input_schema
                    properties: dict[str, dict[str, Any]] = schema.get("properties", {})
                    targets.setdefault(namespace, {})[tool.name] = {
                        "name": tool.name,
                        "mutating": registry.kind(tool.name) == "mutating",
                        "description": tool.description or "",
                        "inputSchema": {
                            "type": "object",
                            "properties": {
                                name: gateway_property(value) for name, value in properties.items()
                            },
                            "required": list(schema.get("required", [])),
                        },
                    }
    return {namespace: list(tools.values()) for namespace, tools in sorted(targets.items())}


def intake(sims: Mapping[str, Source], lifecycle: Lifecycle) -> Webhook:
    def receive(
        source_id: str, payload: Mapping[str, Any]
    ) -> list[tuple[AlertEvent, Incident | None]]:
        return [(event, lifecycle.receive(event)) for event in sims[source_id].to_events(payload)]

    return receive


def http_intake(config: Config, url: str, store: EventStore) -> Webhook:
    """Sends a webhook to the intake webhook, as a monitoring system outside IncidentMesh would."""
    token = config.intake_token.get_secret_value() if config.intake_token else None
    headers = {"Authorization": f"Bearer {token}"} if token else {}

    def send(
        source_id: str, payload: Mapping[str, Any]
    ) -> list[tuple[AlertEvent, Incident | None]]:
        response = httpx.post(
            f"{url.rstrip('/')}/{source_id}", json=payload, headers=headers, timeout=60
        )
        response.raise_for_status()
        return [
            (
                AlertEvent.model_validate(received["event"]),
                store.get_incident(received["incident_id"]) if received["incident_id"] else None,
            )
            for received in response.json()
        ]

    return send


def notify(send: Webhook, source_id: str) -> Callable[[Mapping[str, Any]], None]:
    def notification(payload: Mapping[str, Any]) -> None:
        send(source_id, payload)

    return notification


def legacy_monitor(
    ssm: "SSMClient", environment: Callable[[], DemoEnvironment | None]
) -> Callable[[], Endpoint | None]:
    """The legacy monitor's address and API key, from the demo environment (#140). Both are read
    on each call: a rebuilt `demo-env` gives the monitor a new key under the same parameter name,
    and a warm process must not keep the old one."""

    def endpoint() -> Endpoint | None:
        found = environment()
        if found is None or found.legacy_monitor_url is None:
            return None
        name = found.legacy_monitor_key_parameter
        if name is None:
            return None
        value = ssm.get_parameter(Name=name, WithDecryption=True)["Parameter"].get("Value")
        return Endpoint(found.legacy_monitor_url, value or "")

    return endpoint


def demo_environment(ssm: "SSMClient", name: str) -> Callable[[], DemoEnvironment | None]:
    """Reads what the demo-env stack made from its SSM parameter, or None while it is down."""

    def read() -> DemoEnvironment | None:
        try:
            value = ssm.get_parameter(Name=name)["Parameter"].get("Value", "")
        except ssm.exceptions.ParameterNotFound:
            return None
        return DemoEnvironment.model_validate_json(value)

    return read
