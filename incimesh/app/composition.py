"""The composition root: the one place that reads configuration and picks implementations."""

from dataclasses import dataclass

from incimesh.app.config import Config, Service, SourceConfig, load_sources

PROFILE_SOURCE_TYPES = {
    "local": {"sim_alertmanager", "sim_legacy_monitor"},
    "aws": {"cloudwatch", "sim_legacy_monitor"},
}


@dataclass(frozen=True)
class Runtime:
    config: Config
    sources: tuple[SourceConfig, ...]
    services: dict[str, Service]


def build(config: Config) -> Runtime:
    catalog = load_sources(config.sources_file)
    unavailable = {s.type for s in catalog.sources} - PROFILE_SOURCE_TYPES[config.profile]
    if unavailable:
        raise ValueError(f"the {config.profile} profile has no adapter for {sorted(unavailable)}")
    return Runtime(config=config, sources=catalog.sources, services=catalog.services)
