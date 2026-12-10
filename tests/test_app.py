import threading
import time
from datetime import timedelta
from pathlib import Path
from typing import cast

import pytest
import yaml
from fastapi.testclient import TestClient
from langchain_ollama import ChatOllama
from langchain_openrouter import ChatOpenRouter
from langfuse.langchain import CallbackHandler
from pydantic import ValidationError

from incimesh.app.composition import Runtime, build, chat_model, tracers
from incimesh.app.config import AwsResources, Config, load_sources
from incimesh.app.langfuse_address import RemoteLangfuseError
from incimesh.app.main import app, create_app, run_worker
from incimesh.core.models import Actor, AlertEvent
from tests.helpers import current, events, fire, local_runtime, settle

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
    resources = {name: f"{name}-value" for name in AwsResources.model_fields}
    config = Config.from_env(
        {
            "INCIMESH_PROFILE": "aws",
            "INCIMESH_SOURCES": "aws.yaml",
            "INCIMESH_DATA": "/tmp/incimesh",
            "INCIMESH_AUTO_CLOSE": "true",
            "INCIMESH_VERIFY_DELAY": "130",
            "INCIMESH_STUCK_AFTER": "600",
            "INCIMESH_AUTH": "oidc",
            "INCIMESH_OIDC_ISSUER": "https://issuer.example",
            "INCIMESH_OIDC_CLIENT_ID": "client-1",
            **{f"INCIMESH_AWS_{name.upper()}": value for name, value in resources.items()},
        }
    )
    assert config == Config(
        profile="aws",
        sources_file=Path("aws.yaml"),
        data_dir=Path("/tmp/incimesh"),
        auto_close=True,
        verify_delay=130.0,
        stuck_after=timedelta(minutes=10),
        auth="oidc",
        oidc_issuer="https://issuer.example",
        oidc_client_id="client-1",
        aws=AwsResources.model_validate(resources),
    )
    config = Config.from_env(
        {
            "INCIMESH_MODEL": "openrouter:openai/gpt-6-luna-20260922",
            "INCIMESH_REASONING_EFFORT": "low",
            "INCIMESH_MODEL_PROVIDER": "openai",
            "INCIMESH_RETRIEVER": "embeddings",
            "INCIMESH_TRACING": "langfuse",
        }
    )
    assert (config.model, config.reasoning_effort) == (
        "openrouter:openai/gpt-6-luna-20260922",
        "low",
    )
    assert (config.retriever, config.tracing) == ("embeddings", "langfuse")
    assert config.model_provider == "openai"


def test_config_rejects_an_unknown_model_provider():
    with pytest.raises(ValidationError, match="model"):
        Config(model="gpt-6-luna")


def test_configuration_selects_the_model_without_calling_it(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")

    hosted = chat_model(
        Config(
            model="openrouter:openai/gpt-6-luna-20260922",
            reasoning_effort="low",
            model_provider="openai",
        )
    )
    routed = chat_model(Config(model="openrouter:openai/gpt-6-luna-20260922"))
    local = chat_model(Config(model="ollama:qwen3:8b"))

    assert isinstance(hosted, ChatOpenRouter) and isinstance(routed, ChatOpenRouter)
    assert hosted.model_name == "openai/gpt-6-luna-20260922"
    assert hosted.reasoning == {"effort": "low"}
    assert hosted.openrouter_provider == {
        "require_parameters": True,
        "only": ["openai"],
        "allow_fallbacks": False,
    }
    assert routed.openrouter_provider == {"require_parameters": True}
    assert routed.reasoning is None
    assert isinstance(local, ChatOllama)
    assert local.model == "qwen3:8b"


def test_tracing_is_off_by_default_and_langfuse_when_configured(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setenv("LANGFUSE_BASE_URL", "http://localhost:3100")
    assert tracers(Config()) == []
    assert [type(t) for t in tracers(Config(tracing="langfuse"))] == [CallbackHandler]


def test_tracing_refuses_a_langfuse_that_isnt_on_this_machine(monkeypatch: pytest.MonkeyPatch):
    for key in ("LANGFUSE_BASE_URL", "LANGFUSE_HOST", "INCIMESH_LANGFUSE_ALLOW_REMOTE"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "pk-lf-test")

    with pytest.raises(RemoteLangfuseError, match="cloud.langfuse.com"):
        tracers(Config(tracing="langfuse"))


def test_build_rejects_sources_the_profile_has_no_adapter_for(tmp_path: Path):
    path = write_sources(
        tmp_path,
        {"sources": [{"id": "cloudwatch-prod", "type": "cloudwatch"}], "services": {}},
    )

    with pytest.raises(ValueError, match="no adapter for \\['cloudwatch'\\]"):
        build(Config(sources_file=path))


def test_health_endpoint(tmp_path: Path):
    client = TestClient(create_app(build(Config(sources_file=LOCAL_SOURCES, data_dir=tmp_path))))

    response = client.get("/api/health")

    assert response.status_code == 200
    assert response.json() == {
        "status": "ok",
        "profile": "local",
        "sources": ["alertmanager", "legacy-monitor"],
        "commit": None,
        "release": None,
    }


def test_health_reports_the_deployed_commit_and_release(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    monkeypatch.setenv("INCIMESH_SOURCES", str(LOCAL_SOURCES))
    monkeypatch.setenv("INCIMESH_DATA", str(tmp_path))
    monkeypatch.setenv("INCIMESH_COMMIT", "0123456789abcdef")
    monkeypatch.setenv("INCIMESH_RELEASE", "v0.1.0")
    client = TestClient(app())

    health = client.get("/api/health").json()
    details = client.get("/api/health/details").json()

    assert (health["commit"], health["release"]) == ("0123456789abcdef", "v0.1.0")
    assert (details["commit"], details["release"]) == ("0123456789abcdef", "v0.1.0")


def test_app_factory_uses_the_environment(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    monkeypatch.setenv("INCIMESH_SOURCES", str(LOCAL_SOURCES))
    monkeypatch.setenv("INCIMESH_DATA", str(tmp_path))

    assert TestClient(app()).get("/api/health").json()["profile"] == "local"


def test_the_worker_delivers_the_outbox_while_the_server_runs(tmp_path: Path):
    runtime = build(Config(sources_file=LOCAL_SOURCES, data_dir=tmp_path))
    alert = AlertEvent(
        source="legacy-monitor",
        source_alert_id="chk-checkout-http-5xx",
        status="firing",
        service="checkout",
        alert_type="error_rate",
        summary="checkout-http-5xx is failing",
        fired_at=runtime.clock(),
    )
    incident = runtime.lifecycle.receive(alert)
    assert incident is not None
    runtime.lifecycle.acknowledge(incident.id, Actor(type="human", id="ana"))

    with TestClient(create_app(runtime, tick_seconds=0.01)):
        deadline = time.monotonic() + 5
        while runtime.store.pending_actions() and time.monotonic() < deadline:
            time.sleep(0.01)

    assert runtime.store.pending_actions() == []


def test_the_worker_keeps_going_after_a_failed_tick():
    stop = threading.Event()
    ticks: list[int] = []

    class Flaky:
        def tick(self) -> None:
            ticks.append(len(ticks))
            if len(ticks) == 1:
                raise RuntimeError("one bad tick")
            stop.set()

    run_worker(cast(Runtime, Flaky()), stop, interval=0)

    assert ticks == [0, 1]


def test_the_decision_endpoint(tmp_path: Path):
    runtime = local_runtime(tmp_path)
    client = TestClient(create_app(runtime))
    incident = fire(runtime, "bad-deploy-checkout")

    def decide(decision: str, actor: str = "Ana", incident_id: str = incident.id):
        return client.post(
            f"/api/incidents/{incident_id}/decisions", json={"decision": decision, "actor": actor}
        )

    assert decide("approve", incident_id="inc-unknown").status_code == 404
    assert decide("approve").status_code == 409
    assert decide("snooze").status_code == 422
    settle(runtime)
    assert decide("approve", actor="Mallory").status_code == 403

    approved = decide("approve")
    assert approved.status_code == 200
    assert approved.json()["state"] == "acknowledged"
    assert approved.json()["investigation_status"] == "running"
    settle(runtime)
    assert current(runtime, incident.id).state == "closed"
    assert decide("resolve").status_code == 409


def test_acknowledge_escalate_and_resolve_by_decision(tmp_path: Path):
    runtime = local_runtime(tmp_path)
    client = TestClient(create_app(runtime))
    incident = fire(runtime, "bad-deploy-checkout")
    url = f"/api/incidents/{incident.id}/decisions"

    escalated = client.post(url, json={"decision": "escalate", "actor": "Ana"})
    acknowledged = client.post(url, json={"decision": "acknowledge", "actor": "Ben"})
    resolved = client.post(url, json={"decision": "resolve", "actor": "Ben"})

    assert [r.json()["state"] for r in (escalated, acknowledged, resolved)] == [
        "open",
        "acknowledged",
        "closed",
    ]
    assert [e.actor.id for e in events(runtime, incident.id, "acknowledged")] == ["Ben"]
