"""Configuration and the sources file (sources plus the service catalog)."""

from collections.abc import Mapping
from datetime import timedelta
from pathlib import Path
from typing import Literal, Self

import yaml
from pydantic import ConfigDict, Field, SecretStr, model_validator

from incimesh.core.models import Model, Owner


class SourceConfig(Model):
    """One alert source. Type-specific settings, such as `region`, are kept as extra fields."""

    model_config = ConfigDict(frozen=True, extra="allow")

    id: str
    type: Literal["sim_alertmanager", "sim_legacy_monitor", "cloudwatch"]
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
    model: str = Field(default="scripted", pattern=r"^(scripted|openrouter:.+|ollama:.+)$")
    """`scripted`, `openrouter:<model ID>` or `ollama:<model>`."""
    reasoning_effort: Literal["minimal", "low", "medium", "high"] | None = None
    """For a real model; None leaves the provider's default."""
    model_provider: str | None = None
    """For an OpenRouter model: the one provider to serve it, such as `anthropic`."""
    retriever: Literal["bm25", "embeddings"] = "bm25"
    """`embeddings` needs the optional `embeddings` dependency group."""
    embedding_model: str = "jinaai/jina-embeddings-v2-small-en"
    """The fastembed model the `embeddings` retriever runs (#97)."""
    relevance_model: str = "Xenova/ms-marco-MiniLM-L-6-v2"
    """The fastembed cross-encoder that drops unrelated `embeddings` search results (#105)."""
    tracing: Literal["off", "langfuse"] = "off"
    """`langfuse` reads its keys and address from the `LANGFUSE_*` environment variables."""
    investigation_workers: int = 4
    """Threads running investigations in the server; 0 runs each job as it is submitted."""
    grouping_window: timedelta = timedelta(minutes=15)
    auto_close: bool = False
    """Close an incident on its own once every grouped alert has recovered."""
    slack_bot_token: SecretStr | None = None
    slack_app_token: SecretStr | None = None
    """For Socket Mode, which receives button clicks."""
    slack_channel: str | None = None
    """The channel for incident messages. Slack is on when it and both tokens are set (#107)."""

    @classmethod
    def from_env(cls, env: Mapping[str, str]) -> Self:
        values = {
            "profile": env.get("INCIMESH_PROFILE"),
            "sources_file": env.get("INCIMESH_SOURCES"),
            "data_dir": env.get("INCIMESH_DATA"),
            "auto_close": env.get("INCIMESH_AUTO_CLOSE"),
            "model": env.get("INCIMESH_MODEL"),
            "reasoning_effort": env.get("INCIMESH_REASONING_EFFORT"),
            "model_provider": env.get("INCIMESH_MODEL_PROVIDER"),
            "retriever": env.get("INCIMESH_RETRIEVER"),
            "tracing": env.get("INCIMESH_TRACING"),
            "slack_bot_token": env.get("SLACK_BOT_TOKEN") or None,
            "slack_app_token": env.get("SLACK_APP_TOKEN") or None,
            "slack_channel": env.get("INCIMESH_SLACK_CHANNEL") or None,
        }
        return cls.model_validate({k: v for k, v in values.items() if v is not None})
