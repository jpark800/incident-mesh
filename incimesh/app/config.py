"""Configuration and the sources file (sources plus the service catalog)."""

from collections.abc import Mapping
from datetime import timedelta
from pathlib import Path
from typing import Literal, Self

import yaml
from pydantic import ConfigDict, Field, SecretStr, field_validator, model_validator

from incimesh.core.models import Model, Owner


class SourceConfig(Model):
    """One alert source. Type-specific settings, such as `region`, are kept as extra fields."""

    model_config = ConfigDict(frozen=True, extra="allow")

    id: str
    type: Literal["sim_alertmanager", "sim_legacy_monitor", "cloudwatch", "sim_legacy_monitor_api"]
    simulates: str | None = None
    """For a simulated source: the source ID whose scenario alerts it fires."""


class Service(Model):
    """Where a service's data lives. Each entry names a source, or a tool server's namespace."""

    owner: Owner | None = None
    metrics: tuple[str, ...] = ()
    logs: tuple[str, ...] = ()
    deploys: tuple[str, ...] = ()
    actions: tuple[str, ...] = ()


class SourcesFile(Model):
    sources: tuple[SourceConfig, ...]
    services: dict[str, Service]

    @model_validator(mode="after")
    def known_sources(self) -> Self:
        ids = [source.id for source in self.sources]
        if len(ids) != len(set(ids)):
            raise ValueError("source IDs must be unique")
        for name, service in self.services.items():
            unknown = set(service.metrics + service.logs) - set(ids)
            if unknown:
                raise ValueError(f"service {name} names unknown sources: {sorted(unknown)}")
        return self


def load_sources(path: Path) -> SourcesFile:
    return SourcesFile.model_validate(yaml.safe_load(path.read_text()))


class AwsResources(Model):
    """Where the AWS profile keeps things: Terraform sets these as `INCIMESH_AWS_*` variables."""

    region: str
    table: str
    """The event log, incidents, approvals, outbox and settings."""
    sim_table: str
    """The simulator's and simulated sources' state."""
    checkpoint_table: str
    bucket: str
    """Large tool outputs, and checkpoints too large for DynamoDB."""
    vector_bucket: str
    vector_index: str
    jobs_queue_url: str
    jobs_queue_arn: str
    schedule_group: str
    scheduler_role_arn: str
    """The role EventBridge Scheduler sends jobs to the queue with."""
    agent_runtime_arn: str | None = None
    """The agent on AgentCore Runtime, which the jobs Lambda runs investigations on."""
    intake_url: str | None = None
    """The intake webhook, where the simulated sources send their alerts. The agent fires no
    alerts, so it has none."""
    key_provider: str
    """The AgentCore Identity API key provider holding the OpenRouter key (#120)."""
    workload_name: str | None = None
    """The workload identity a Lambda reads the OpenRouter key with. The agent uses its own."""
    ssm_prefix: str
    """SSM parameters under this path hold the Slack secrets and the intake token."""
    demo_parameter: str | None = None
    """The SSM parameter where the demo-env stack names what it made (#134). Without it, scenarios
    run on the simulator, as in phase 5."""
    gateway_url: str | None = None
    """The AgentCore Gateway's MCP endpoint (#138). With it, the agent's telemetry and action tools
    go through the Gateway; without it, they run in the process, as in phase 5."""
    timers_dead_letter_arn: str | None = None
    """Where EventBridge Scheduler puts a due job it couldn't send to the jobs queue (#145)."""
    dead_letter_queues: tuple[str, ...] = ()
    """The dead-letter queues' URLs, comma-separated in the environment. The health page shows how
    many messages each holds (#145)."""

    @field_validator("dead_letter_queues", mode="before")
    @classmethod
    def _split(cls, value: object) -> object:
        return tuple(url for url in value.split(",") if url) if isinstance(value, str) else value

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> Self:
        prefix = "INCIMESH_AWS_"
        values = {k[len(prefix) :].lower(): v for k, v in env.items() if k.startswith(prefix)}
        return cls.model_validate(values)


class Config(Model):
    profile: Literal["local", "aws"] = "local"
    sources_file: Path = Path("config/local/sources.yaml")
    data_dir: Path = Path(".incimesh")
    scenarios_dir: Path = Path("scenarios")
    memory_dir: Path = Path("data")
    """The seed memory: `runbooks/` and `incidents/`."""
    evals_dir: Path = Path("data/evals")
    """The model comparison and judge validation that the dashboard shows."""
    dashboard_dir: Path = Path("dashboard/dist")
    """The built dashboard, which the server serves once it exists."""
    model: str = Field(
        default="scripted", pattern=r"^(scripted|openrouter:.+|ollama:.+|bedrock:.+)$"
    )
    """`scripted`, `openrouter:<model ID>`, `ollama:<model>` or `bedrock:<model or profile ID>`."""
    reasoning_effort: Literal["minimal", "low", "medium", "high"] | None = None
    """For a real model; None leaves the provider's default."""
    model_provider: str | None = None
    """For an OpenRouter model: the one provider to serve it, such as `anthropic`."""
    retriever: Literal["bm25", "embeddings"] = "bm25"
    """`embeddings` needs the optional `embeddings` dependency group."""
    embedding_model: str = "jinaai/jina-embeddings-v2-small-en"
    """The fastembed model the `embeddings` retriever runs (#97), or a hosted one:
    `openrouter:<model ID>` or `bedrock:<model ID>`."""
    embedding_provider: str | None = None
    """For an OpenRouter embedding model: the one provider to serve it."""
    relevance_model: str = "Xenova/ms-marco-MiniLM-L-6-v2"
    """The fastembed cross-encoder that drops unrelated `embeddings` search results (#105)."""
    tracing: Literal["off", "langfuse"] = "off"
    """`langfuse` reads its keys and address from the `LANGFUSE_*` environment variables."""
    investigation_workers: int = 4
    """Threads running investigations in the server; 0 runs each job as it is submitted."""
    grouping_window: timedelta = timedelta(minutes=15)
    verify_delay: float = 0.0
    """Seconds to wait after an action before checking its alerts' metrics. On AWS the tools read
    one-minute averages, so the latest holds only requests made after the fix once a little over
    two minutes have passed (#137)."""
    auto_close: bool = False
    """Close an incident on its own once every grouped alert has recovered."""
    stuck_after: timedelta = timedelta(minutes=15)
    """How long a running investigation may go without a new step before the stuck-run sweeper
    sends its job again (#144). From the environment, in seconds."""
    slack_bot_token: SecretStr | None = None
    slack_app_token: SecretStr | None = None
    """For Socket Mode, which receives button clicks."""
    slack_channel: str | None = None
    """The channel for incident messages. Slack is on when it and both tokens are set (#107)."""
    slack_signing_secret: SecretStr | None = None
    """On AWS, Slack sends clicks over HTTP, signed with this secret, instead of Socket Mode."""
    openrouter_api_key: SecretStr | None = None
    intake_token: SecretStr | None = None
    """Required as a bearer token on the intake webhook, when set."""
    auth: Literal["off", "oidc"] = "off"
    oidc_issuer: str | None = None
    oidc_client_id: str | None = None
    """The ID tokens' audience."""
    oidc_groups_claim: str = "cognito:groups"
    """The ID token claim that lists the caller's groups."""
    admin_group: str = "admin"
    """Only its members can change settings when auth is on."""
    launches_per_person: int | None = None
    """How many scenarios one person can launch in a UTC day; the admin group has no such limit.
    None for no limit (#143)."""
    launches_per_day: int | None = None
    """How many scenarios everyone together can launch in a UTC day. None for no limit."""
    aws: AwsResources | None = None
    commit: str | None = None
    """The deployed commit, which the deploy sets (#157); None for a local run."""
    release: str | None = None
    """The release tag on the deployed commit, once it has one (#158)."""

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> Self:
        values = {
            "profile": env.get("INCIMESH_PROFILE"),
            "sources_file": env.get("INCIMESH_SOURCES"),
            "scenarios_dir": env.get("INCIMESH_SCENARIOS"),
            "data_dir": env.get("INCIMESH_DATA"),
            "auto_close": env.get("INCIMESH_AUTO_CLOSE"),
            "verify_delay": env.get("INCIMESH_VERIFY_DELAY"),
            "model": env.get("INCIMESH_MODEL"),
            "reasoning_effort": env.get("INCIMESH_REASONING_EFFORT"),
            "model_provider": env.get("INCIMESH_MODEL_PROVIDER"),
            "retriever": env.get("INCIMESH_RETRIEVER"),
            "tracing": env.get("INCIMESH_TRACING"),
            "slack_bot_token": env.get("SLACK_BOT_TOKEN") or None,
            "slack_app_token": env.get("SLACK_APP_TOKEN") or None,
            "slack_channel": env.get("INCIMESH_SLACK_CHANNEL") or None,
            "openrouter_api_key": env.get("OPENROUTER_API_KEY") or None,
            "embedding_model": env.get("INCIMESH_EMBEDDING_MODEL"),
            "embedding_provider": env.get("INCIMESH_EMBEDDING_PROVIDER"),
            "auth": env.get("INCIMESH_AUTH"),
            "oidc_issuer": env.get("INCIMESH_OIDC_ISSUER"),
            "oidc_client_id": env.get("INCIMESH_OIDC_CLIENT_ID"),
            "launches_per_person": env.get("INCIMESH_LAUNCHES_PER_PERSON"),
            "launches_per_day": env.get("INCIMESH_LAUNCHES_PER_DAY"),
            "stuck_after": float(env["INCIMESH_STUCK_AFTER"])
            if "INCIMESH_STUCK_AFTER" in env
            else None,
            "aws": AwsResources.from_env(env) if env.get("INCIMESH_PROFILE") == "aws" else None,
            "commit": env.get("INCIMESH_COMMIT") or None,
            "release": env.get("INCIMESH_RELEASE") or None,
        }
        return cls.model_validate({k: v for k, v in values.items() if v is not None})
