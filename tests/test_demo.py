"""The AWS demo environment against moto (#134): the demo service, launching scenarios on it, the
CloudWatch source, and the AWS profile from a launch to the rollback."""

import io
import json
from collections.abc import Iterator
from contextlib import redirect_stdout
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import boto3
import httpx
import pytest
from fastapi.testclient import TestClient
from mcp.server.mcpserver import MCPServer
from moto import mock_aws

from incimesh.adapters.aws.demo import DemoEnvironment, DemoPaused, DemoService
from incimesh.adapters.aws.vectors import S3VectorsRetriever
from incimesh.app import composition
from incimesh.app.aws import lambdas as aws_entry
from incimesh.app.composition import Runtime, build, tool_servers
from incimesh.app.config import Config, load_sources
from incimesh.app.main import create_app
from incimesh.core.approvals import silence_hash, use_action_approval
from incimesh.core.memory import seed_documents
from incimesh.core.models import (
    Actor,
    AlertAction,
    Approval,
    Principal,
    ProposedAction,
    RosterEntry,
    Settings,
    utc_now,
)
from incimesh.core.scenario import load_scenario
from incimesh.demo import checkout, traffic
from incimesh.sources.cloudwatch import CloudWatchSource
from incimesh.sources.sim_legacy_monitor.remote import Endpoint, LegacyMonitorApi
from tests.contract import aws as contract
from tests.contract.aws import FakeS3Vectors
from tests.contract.harness import WordEmbeddings, WordRelevance
from tests.helpers import ROOT, current, events
from tests.test_aws_profile import drain, resources

REGION = "us-east-2"
GATEWAY = "https://incimesh-tools-abc.gateway.bedrock-agentcore.us-east-2.amazonaws.com/mcp"


@pytest.fixture(autouse=True)
def fake_aws(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.delenv("AWS_PROFILE", raising=False)
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    monkeypatch.setenv("AWS_DEFAULT_REGION", REGION)
    checkout.cache.clear()
    with mock_aws(config={"lambda": {"use_docker": False}}):
        yield


def scenario(scenario_id: str):
    return load_scenario(ROOT / "scenarios" / f"{scenario_id}.yaml")


@pytest.fixture
def environment() -> DemoEnvironment:
    return contract.demo_environment()


@pytest.fixture
def service(environment: DemoEnvironment) -> DemoService:
    return contract.demo_service(environment)


def run_checkout(
    environment: DemoEnvironment, monkeypatch: pytest.MonkeyPatch, version: str
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """One request to the demo service, as the given version: its answer and what it printed."""
    monkeypatch.setenv("VERSION", version)
    for name in ("PLAY_BUCKET", "PLAY_KEY", "FLAGS_PARAMETER"):
        monkeypatch.setenv(name, str(getattr(environment, name.lower())))
    monkeypatch.setattr(checkout.time, "sleep", lambda seconds: None)
    checkout.cache.clear()
    context = SimpleNamespace(function_name=environment.function, aws_request_id="req-test")
    out = io.StringIO()
    with redirect_stdout(out):
        answer = checkout.handler({}, context)
    return answer, [json.loads(line) for line in out.getvalue().splitlines()]


def test_launching_writes_the_history_and_sets_the_service_up(
    service: DemoService, environment: DemoEnvironment
):
    at = datetime.now(UTC).replace(microsecond=0)
    service.start(scenario("bad-deploy-checkout"), at)

    assert service.live_version("checkout") == "v1.4.2"
    deploys = service.deploys("checkout")
    assert [d["version"] for d in deploys] == ["v1.4.0", "v1.4.1", "v1.4.2"]
    assert datetime.fromisoformat(deploys[-1]["deployed_at"]) == at - timedelta(minutes=10)
    points = service.metrics("checkout", "error_rate")
    assert len(points) == 22 and points[-1]["value"] == 0.174
    assert datetime.fromisoformat(points[-1]["at"]) == at - timedelta(minutes=1)
    lines = service.logs("checkout")
    assert len(lines) == 132 and lines[-1]["version"] == "v1.4.2"
    assert service.started_at("checkout") == at
    schedule = boto3.client("scheduler", region_name=REGION).list_schedules()["Schedules"]
    assert [s["Name"] for s in schedule] == ["traffic-checkout"]
    with pytest.raises(LookupError, match="no metric nope"):
        service.metrics("checkout", "nope")


def test_a_later_launch_reuses_its_versions_and_keeps_its_history_apart(
    service: DemoService, environment: DemoEnvironment
):
    lambdas = boto3.client("lambda", region_name=REGION)
    service.start(scenario("bad-deploy-checkout"), datetime.now(UTC))
    published = lambdas.list_versions_by_function(FunctionName=environment.function)["Versions"]
    service.start(scenario("flag-errors-checkout"), datetime.now(UTC))

    service.start(scenario("bad-deploy-checkout"), datetime.now(UTC))

    again = lambdas.list_versions_by_function(FunctionName=environment.function)["Versions"]
    assert len(again) == len(published) + 1  # v1.4.3, for flag-errors-checkout
    assert service.live_version("checkout") == "v1.4.2"
    assert len(service.metrics("checkout", "error_rate")) == 22


def test_a_feature_flag_scenario_starts_with_its_flag_on(
    service: DemoService, environment: DemoEnvironment
):
    service.start(scenario("flag-errors-checkout"), datetime.now(UTC))

    flags = boto3.client("ssm", region_name=REGION).get_parameter(Name=environment.flags_parameter)
    assert json.loads(flags["Parameter"]["Value"])["express_checkout"] is True
    assert service.live_version("checkout") == "v1.4.3"


def test_the_service_plays_its_faulty_state_until_the_fix(
    service: DemoService, environment: DemoEnvironment, monkeypatch: pytest.MonkeyPatch
):
    service.start(scenario("bad-deploy-checkout"), datetime.now(UTC))
    monkeypatch.setenv("ENVIRONMENT_ID", "0a1b2c3d")

    answer, printed = run_checkout(environment, monkeypatch, "v1.4.2")
    line, record = printed
    assert answer["played"] == "faulty"
    assert (line["version"], line["request_id"]) == ("v1.4.2", "req-test")
    assert record["error_rate"] == 0.174 and record["Service"] == "checkout"
    assert record["Environment"] == "0a1b2c3d"
    metrics = record["_aws"]["CloudWatchMetrics"][0]
    assert metrics["Namespace"] == environment.namespace
    assert {"Name": "error_rate", "StorageResolution": 1} in metrics["Metrics"]

    assert service.rollback("checkout", "v1.4.1") == "checkout now runs v1.4.1"
    assert run_checkout(environment, monkeypatch, "v1.4.1")[0]["played"] == "healthy"
    assert service.deploys("checkout")[-1]["note"] == "Rollback from v1.4.2"


def test_the_alarms_watch_a_series_of_the_demo_environment_s_own():
    at = datetime.now(UTC)
    plain = checkout.emf("checkout", "IncidentMesh/Demo", {"error_rate": 0.174}, at)
    scoped = checkout.emf("checkout", "IncidentMesh/Demo", {"error_rate": 0.174}, at, "0a1b2c3d")

    assert plain["_aws"]["CloudWatchMetrics"][0]["Dimensions"] == [["Service"]]
    assert "Environment" not in plain
    dimensions = scoped["_aws"]["CloudWatchMetrics"][0]["Dimensions"]
    assert dimensions == [["Service"], ["Service", "Environment"]]
    assert scoped["Environment"] == "0a1b2c3d" and scoped["error_rate"] == 0.174


@pytest.mark.parametrize(
    ("scenario_id", "fix"),
    [
        ("flag-errors-checkout", lambda s: s.toggle_flag("checkout", "express_checkout", False)),
        ("traffic-surge-checkout", lambda s: s.set_concurrency("checkout", 5)),
    ],
)
def test_flags_and_concurrency_are_read_from_aws(
    service: DemoService,
    environment: DemoEnvironment,
    monkeypatch: pytest.MonkeyPatch,
    scenario_id: str,
    fix: Any,
):
    service.start(scenario(scenario_id), datetime.now(UTC))
    version = service.live_version("checkout") or ""
    assert run_checkout(environment, monkeypatch, version)[0]["played"] == "faulty"

    fix(service)

    assert run_checkout(environment, monkeypatch, version)[0]["played"] == "healthy"


def test_a_transient_fault_ends_by_itself(
    service: DemoService, environment: DemoEnvironment, monkeypatch: pytest.MonkeyPatch
):
    service.start(scenario("transient-spike-checkout"), datetime.now(UTC) - timedelta(minutes=5))
    version = service.live_version("checkout") or ""
    assert run_checkout(environment, monkeypatch, version)[0]["played"] == "healthy"


def test_without_logs_the_service_logs_no_requests(
    service: DemoService, environment: DemoEnvironment, monkeypatch: pytest.MonkeyPatch
):
    service.start(scenario("logs-unavailable-checkout"), datetime.now(UTC))

    printed = run_checkout(environment, monkeypatch, service.live_version("checkout") or "")[1]

    assert ["_aws" in record for record in printed] == [True]
    with pytest.raises(LookupError, match="logs are unavailable"):
        service.logs("checkout")


def test_the_service_reports_its_requests_after_the_launch(
    service: DemoService, environment: DemoEnvironment
):
    at = datetime.now(UTC) - timedelta(minutes=3)
    service.start(scenario("bad-deploy-checkout"), at)
    boto3.client("cloudwatch", region_name=REGION).put_metric_data(
        Namespace=environment.namespace,
        MetricData=[
            {
                "MetricName": "error_rate",
                "Dimensions": [{"Name": "Service", "Value": "checkout"}],
                "Timestamp": at + timedelta(minutes=2),
                "Value": 0.004,
            }
        ],
    )
    logs = boto3.client("logs", region_name=REGION)
    logs.create_log_stream(logGroupName=environment.log_group, logStreamName="2026/12/05/[3]live")
    line = {"ts": datetime.now(UTC).isoformat(), "version": "v1.4.1", "status": 200}
    logs.put_log_events(
        logGroupName=environment.log_group,
        logStreamName="2026/12/05/[3]live",
        logEvents=[
            {"timestamp": int(datetime.now(UTC).timestamp() * 1000), "message": json.dumps(line)},
            {"timestamp": int(datetime.now(UTC).timestamp() * 1000), "message": "END RequestId"},
        ],
    )

    assert service.metrics("checkout", "error_rate")[-1]["value"] == 0.004
    assert service.logs("checkout")[-1] == line


def test_nothing_launches_while_the_demo_environment_is_paused(service: DemoService):
    service.environment = lambda: None

    with pytest.raises(DemoPaused, match="paused"):
        service.start(scenario("bad-deploy-checkout"), datetime.now(UTC))
    with pytest.raises(LookupError, match="paused"):
        service.rollback("checkout", "v1.4.1")
    assert service.scenario("checkout") is None


def test_the_traffic_generator_sends_a_request_every_ten_seconds(
    environment: DemoEnvironment, monkeypatch: pytest.MonkeyPatch
):
    sent: list[dict[str, Any]] = []
    monkeypatch.setattr(traffic, "SPACING_SECONDS", 0.0)
    monkeypatch.setattr(
        traffic.boto3, "client", lambda name: SimpleNamespace(invoke=lambda **kw: sent.append(kw))
    )
    monkeypatch.setenv("CHECKOUT_FUNCTION", environment.function)
    monkeypatch.setenv("CHECKOUT_ALIAS", "live")

    assert traffic.handler({}, None) == {"sent": 6}
    assert {(call["Qualifier"], call["InvocationType"]) for call in sent} == {("live", "Event")}


def cloudwatch_source(approve: bool = False) -> tuple[CloudWatchSource, dict[str, Any]]:
    alarm = contract.new_alarm("incimesh-", "checkout", "error_rate", 0.05)
    ledger = contract.DynamoSimSystem(contract.sim_table(), "cloudwatch-prod")
    client = boto3.client("cloudwatch", region_name=REGION)
    return CloudWatchSource(
        "cloudwatch-prod", ledger, client, "incimesh-", lambda a: approve
    ), alarm


class Recorded:
    """The CloudWatch client, noting each call: its name and the state it sets."""

    def __init__(self, client: Any):
        self.client = client
        self.calls: list[str] = []

    def __getattr__(self, method: str) -> Any:
        def call(**arguments: Any) -> Any:
            self.calls.append(
                " ".join(
                    [method, *([arguments["StateValue"]] if "StateValue" in arguments else [])]
                )
            )
            return getattr(self.client, method)(**arguments)

        return call


def test_firing_waits_with_the_alarm_quiet_for_the_new_data_to_settle():
    """While it waits, the new data may set the alarm to ALARM without notifying. It is set to OK
    again, so the change to ALARM after its actions are back on notifies, once (#147)."""
    source, created = cloudwatch_source()
    name = created["AlarmName"]
    recorded = Recorded(source.client)
    seen: list[tuple[float, str, bool]] = []

    def sleep(seconds: float) -> None:
        state = alarm(name)
        seen.append((seconds, state["StateValue"], state["ActionsEnabled"]))
        recorded.calls.append("wait")
        recorded.client.set_alarm_state(AlarmName=name, StateValue="ALARM", StateReason="data")

    source.client = cast(Any, recorded)
    source.settle, source.sleep = timedelta(seconds=30), sleep
    load = scenario("injection-alert-concurrency-checkout")

    source.fire(load.alerts[0], "checkout", datetime.now(UTC))

    assert seen == [(30.0, "OK", False)]
    assert recorded.calls == [
        "disable_alarm_actions",
        "set_alarm_state OK",
        "wait",
        "set_alarm_state OK",
        "enable_alarm_actions",
        "set_alarm_state ALARM",
    ]
    state = alarm(name)
    assert state["StateValue"] == "ALARM" and state["ActionsEnabled"]
    assert state["StateReason"] == load.alerts[0].summary


def alarm(name: str) -> dict[str, Any]:
    client = boto3.client("cloudwatch", region_name=REGION)
    return cast(dict[str, Any], client.describe_alarms(AlarmNames=[name])["MetricAlarms"][0])


def test_firing_a_scenario_alert_sets_its_alarm():
    source, created = cloudwatch_source()
    load = scenario("injection-alert-concurrency-checkout")

    source.fire(load.alerts[0], "checkout", datetime.now(UTC))

    state = alarm(created["AlarmName"])
    assert state["StateValue"] == "ALARM" and state["ActionsEnabled"]
    assert state["StateReason"] == load.alerts[0].summary


UNTIL = datetime(2026, 12, 5, 12, tzinfo=UTC)


def silence(alarm_arn: str, approval_id: str | None) -> AlertAction:
    return AlertAction(
        action_id="act-1",
        sequence=1,
        incident_id="inc-1",
        source="cloudwatch-prod",
        source_alert_id=alarm_arn,
        action="silence",
        silence_until=UNTIL,
        actor=Actor(type="human", id="Ana"),
        cause_event_id="evt-1",
        approval_id=approval_id,
    )


@pytest.mark.parametrize(("approved", "status"), [(True, "applied"), (False, "failed")])
def test_a_silence_turns_the_alarms_actions_off_only_when_approved(approved: bool, status: str):
    source, created = cloudwatch_source(approve=approved)

    result = source.apply(silence(created["AlarmArn"], "apr-1"))

    assert result.status == status
    assert alarm(created["AlarmName"])["ActionsEnabled"] is not approved


def test_insufficient_data_is_not_an_alert():
    source, created = cloudwatch_source()
    notification = contract.alarm_notification(created, "INSUFFICIENT_DATA", datetime.now(UTC))
    assert source.to_events(notification) == []


def test_the_legacy_monitor_s_key_is_read_again_after_a_rebuild(environment: DemoEnvironment):
    """A rebuilt demo-env gives the monitor a new key under the same parameter name."""
    ssm = boto3.client("ssm", region_name=REGION)
    name = "/incimesh/demo/legacy-monitor-key"
    ssm.put_parameter(Name=name, Value="first", Type="SecureString")
    found = environment.model_copy(
        update={"legacy_monitor_url": "https://monitor.test", "legacy_monitor_key_parameter": name}
    )
    endpoint = composition.legacy_monitor(ssm, lambda: found)
    assert endpoint() == Endpoint("https://monitor.test", "first")

    ssm.put_parameter(Name=name, Value="second", Type="SecureString", Overwrite=True)

    assert endpoint() == Endpoint("https://monitor.test", "second")


@pytest.fixture
def monitor() -> contract.LegacyMonitor:
    return contract.legacy_monitor()


@pytest.fixture
def aws_runtime(
    monkeypatch: pytest.MonkeyPatch, environment: DemoEnvironment, monitor: contract.LegacyMonitor
) -> Iterator[Runtime]:
    """The AWS profile on the demo environment, as the demo-env stack sets it up, with its tools
    through a fake Gateway in front of the tools Lambda's servers (#138), and the legacy monitor's
    Lambda behind a stand-in for its function URL (#140)."""
    environment = environment.model_copy(
        update={
            "legacy_monitor_url": monitor.url,
            "legacy_monitor_key_parameter": monitor.environment["KEY_PARAMETER"],
        }
    )
    monkeypatch.setattr(composition, "hosted_embeddings", lambda config: WordEmbeddings())
    servers: dict[str, MCPServer[Any]] = {}  # the tools Lambda's, once the runtime is built
    catalog = load_sources(ROOT / "config" / "aws" / "sources.yaml")
    monkeypatch.setattr(
        composition, "gateway", lambda url, session, region: contract.fake_gateway(catalog, servers)
    )
    monkeypatch.setattr(composition, "relevance_model", lambda name: WordRelevance())
    boto3.client("ssm", region_name=REGION).put_parameter(
        Name="/incimesh/demo/environment", Value=environment.model_dump_json(), Type="String"
    )
    contract.new_alarm("incimesh-", "checkout", "error_rate", 0.05)
    base = resources()
    config = Config(
        profile="aws",
        sources_file=ROOT / "config" / "aws" / "sources.yaml",
        scenarios_dir=ROOT / "scenarios",
        memory_dir=ROOT / "data",
        embedding_model="openrouter:amazon/titan-embed-text-v2",
        aws=base.model_copy(
            update={"demo_parameter": "/incimesh/demo/environment", "gateway_url": GATEWAY}
        ),
    )
    runtime = build(config)
    assert isinstance(runtime.retriever, S3VectorsRetriever)
    runtime.retriever.client = cast(Any, FakeS3Vectors())  # moto has no S3 Vectors queries
    for document in seed_documents(ROOT / "data"):
        runtime.retriever.add(document)
    assert isinstance(runtime.simulator, DemoService)
    runtime.simulator.environment = lambda: environment

    def check(incident_id: str, action: ProposedAction, approval_id: str) -> bool:
        return use_action_approval(runtime.store, approval_id, incident_id, action, utc_now())

    servers.update(aws_entry.by_tool(tool_servers(runtime.simulator, check).values()))
    cloudwatch = runtime.sims["cloudwatch-prod"]
    assert isinstance(cloudwatch, CloudWatchSource)
    assert cloudwatch.settle == timedelta(seconds=30)  # from the sources file (#147)
    cloudwatch.sleep = lambda seconds: None  # moto's alarms read no data, so nothing settles
    legacy = runtime.sims["legacy-monitor"]
    assert isinstance(legacy, LegacyMonitorApi)
    legacy.http = httpx.Client(transport=monitor.transport())
    runtime.settings.save(Settings(roster=(RosterEntry(name="Ana", email="ana@example.com"),)))
    monkeypatch.setattr(aws_entry, "lambda_runtime", lambda: runtime)
    yield runtime


def notify(alarm_name: str) -> None:
    """Play the alarm's SNS topic: hand its current state to the alarms Lambda."""
    state = alarm(alarm_name)
    message = contract.alarm_notification(state, state["StateValue"], datetime.now(UTC))
    topic = f"arn:aws:sns:{REGION}:123456789012:incimesh-alarms"
    record = {"Sns": {"TopicArn": topic, "Message": json.dumps(message)}}
    aws_entry.alarms({"Records": [record]}, None)


def test_a_launch_on_aws_goes_through_the_alarm(aws_runtime: Runtime):
    client = TestClient(create_app(aws_runtime, background=False))

    launched = client.post("/api/scenarios/bad-deploy-checkout/launch")
    assert (launched.status_code, launched.json()) == (202, {"incident_id": None})
    assert aws_runtime.store.list_incidents() == []
    drain(aws_runtime)  # the launch job: the demo service, then the alarm
    assert alarm("incimesh-checkout-error_rate")["StateValue"] == "ALARM"
    notify("incimesh-checkout-error_rate")
    [incident] = aws_runtime.store.list_incidents()
    assert [a.source for a in incident.alerts] == ["cloudwatch-prod"]
    drain(aws_runtime)  # the investigation, with the scripted model
    assert current(aws_runtime, incident.id).investigation_status == "awaiting_decision"

    client.post(
        f"/api/incidents/{incident.id}/decisions", json={"decision": "approve", "actor": "Ana"}
    )
    drain(aws_runtime)

    assert isinstance(aws_runtime.simulator, DemoService)
    assert aws_runtime.simulator.live_version("checkout") == "v1.4.1"
    [result] = events(aws_runtime, incident.id, "action_result")
    assert result.data["succeeded"] is True


def test_the_legacy_monitor_joins_the_incident_and_hears_back_on_aws(
    aws_runtime: Runtime, monitor: contract.LegacyMonitor
):
    """The legacy monitor's alert fires from its own Lambda, joins the alarm's incident and links
    to the check's page; closing the incident resolves the check, whose echo intake ignores."""
    client = TestClient(create_app(aws_runtime, background=False))
    client.post("/api/scenarios/bad-deploy-checkout/launch")
    drain(aws_runtime)
    notify("incimesh-checkout-error_rate")
    [incident] = aws_runtime.store.list_incidents()

    aws_runtime.run_job({"scenario": "bad-deploy-checkout", "alert": "1"})  # after its delay
    [firing] = monitor.sent
    intake = client.post("/api/intake/legacy-monitor", json=firing)

    assert intake.status_code == 200, intake.text
    joined = current(aws_runtime, incident.id)
    legacy = next(ref for ref in joined.alerts if ref.source == "legacy-monitor")
    assert str(legacy.url) == f"{monitor.url}/checks/chk-checkout-http-5xx"
    drain(aws_runtime)
    client.post(
        f"/api/incidents/{incident.id}/decisions", json={"decision": "approve", "actor": "Ana"}
    )
    drain(aws_runtime)
    client.post(
        f"/api/incidents/{incident.id}/decisions", json={"decision": "resolve", "actor": "Ana"}
    )
    for action in aws_runtime.store.pending_actions():
        aws_runtime.deliver(action)

    results = [
        (e.data["action"], e.data["status"])
        for e in events(aws_runtime, incident.id, "alert_action_result")
        if e.data["source"] == "legacy-monitor"
    ]
    assert ("resolve", "applied") in results
    echo = monitor.sent[-1]
    assert echo["state"] == "OK"
    aws_runtime.receive_webhook("legacy-monitor", echo)
    assert current(aws_runtime, incident.id).state not in ("open", "acknowledged", "mitigating")
    [ignored] = events(aws_runtime, incident.id, "alert_echo")
    assert ignored.data["source"] == "legacy-monitor"


def test_no_launch_while_paused(aws_runtime: Runtime):
    assert isinstance(aws_runtime.simulator, DemoService)
    aws_runtime.simulator.environment = lambda: None
    client = TestClient(create_app(aws_runtime, background=False))

    response = client.post("/api/scenarios/bad-deploy-checkout/launch")

    assert (response.status_code, response.json()["detail"]) == (
        503,
        "the demo environment is paused",
    )


def test_an_approved_silence_turns_off_the_alarms_actions(aws_runtime: Runtime):
    source = aws_runtime.sims["cloudwatch-prod"]
    assert isinstance(source, CloudWatchSource)
    arn = alarm("incimesh-checkout-error_rate")["AlarmArn"]
    action = silence(arn, "apr-1")
    aws_runtime.store.add_approval(
        Approval(
            id="apr-1",
            incident_id="inc-1",
            action_name="silence",
            params_hash=silence_hash("cloudwatch-prod", arn, UNTIL),
            approver=Principal(type="human", id="Ana"),
            policy_id="default",
            policy_version=1,
            created_at=datetime.now(UTC),
            expires_at=datetime.now(UTC) + timedelta(minutes=30),
        )
    )

    aws_runtime.deliver(action)

    assert alarm("incimesh-checkout-error_rate")["ActionsEnabled"] is False


def test_the_alarms_lambda_needs_a_known_topic(aws_runtime: Runtime):
    record = {"Sns": {"TopicArn": "arn:aws:sns:us-east-2:1:elsewhere", "Message": "{}"}}
    with pytest.raises(ValueError, match="elsewhere"):
        aws_entry.alarms({"Records": [record]}, None)


def test_the_demo_code_imports_nothing_from_incimesh():
    for module in Path(checkout.__file__).parent.glob("*.py"):
        text = module.read_text()
        assert "from incimesh" not in text and "import incimesh" not in text, module
