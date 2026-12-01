from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient
from pydantic import ValidationError

from incimesh.app.composition import build
from incimesh.app.config import Config, load_sources
from incimesh.app.main import app, create_app

ROOT = Path(__file__).resolve().parent.parent
LOCAL_SOURCES = ROOT / "config" / "local" / "sources.yaml"


def write_sources(tmp_path: Path, changes: dict[str, object]) -> Path:
    path = tmp_path / "sources.yaml"
    path.write_text(yaml.safe_dump(yaml.safe_load(LOCAL_SOURCES.read_text()) | changes))
    return path


def test_local_sources_load():
    catalog = load_sources(LOCAL_SOURCES)

    assert [s.id for s in catalog.sources] == ["alertmanager", "legacy-monitor"]
    assert catalog.sources[0].simulates == "cloudwatch-prod"
    owner = catalog.services["checkout"].owner
    assert owner is not None and owner.team == "payments"


def test_services_must_name_known_sources(tmp_path: Path):
    path = write_sources(tmp_path, {"services": {"checkout": {"metrics": ["cloudwatch-prod"]}}})

    with pytest.raises(ValidationError, match="unknown sources"):
        load_sources(path)


def test_source_ids_must_be_unique(tmp_path: Path):
    source = {"id": "legacy-monitor", "type": "sim_legacy_monitor"}
    path = write_sources(tmp_path, {"sources": [source, source]})

    with pytest.raises(ValidationError, match="unique"):
        load_sources(path)


def test_config_reads_the_environment():
    assert Config.from_env({}) == Config()
    config = Config.from_env({"INCIMESH_PROFILE": "aws", "INCIMESH_SOURCES": "aws.yaml"})
    assert config == Config(profile="aws", sources_file=Path("aws.yaml"))


def test_build_rejects_sources_the_profile_has_no_adapter_for(tmp_path: Path):
    path = write_sources(
        tmp_path,
        {"sources": [{"id": "cloudwatch-prod", "type": "cloudwatch"}], "services": {}},
    )

    with pytest.raises(ValueError, match="no adapter for \\['cloudwatch'\\]"):
        build(Config(sources_file=path))


def test_health_endpoint():
    client = TestClient(create_app(build(Config(sources_file=LOCAL_SOURCES))))

    response = client.get("/api/health")

    assert response.status_code == 200
    assert response.json() == {
        "status": "ok",
        "profile": "local",
        "sources": ["alertmanager", "legacy-monitor"],
    }


def test_app_factory_uses_the_environment(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("INCIMESH_SOURCES", str(LOCAL_SOURCES))

    assert TestClient(app()).get("/api/health").json()["profile"] == "local"
