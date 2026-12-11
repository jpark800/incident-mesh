"""The AWS profile end to end, against moto: the composition root's AWS wiring, the intake webhook,
the jobs queue, the agent's job handler and the action adapter Lambda's handler.

The jobs Lambda and the agent are played by draining the queue here, and the DynamoDB stream by
handing each pending outbox item to the action adapter handler.
"""

import argparse
import json
from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import boto3
import pytest
from fastapi.testclient import TestClient
from moto import mock_aws
from pydantic import SecretStr

from incimesh.adapters.aws.jobs import (
    SCHEDULE_RETRIES,
    EventBridgeScheduler,
    job_from,
    schedule_name,
)
from incimesh.adapters.aws.vectors import S3VectorsRetriever
from incimesh.app import composition
from incimesh.app.aws import lambdas as aws_entry
from incimesh.app.cli import seed_memory
from incimesh.app.composition import Runtime, build
from incimesh.app.config import AwsResources, Config
from incimesh.app.main import create_app
from incimesh.core.memory import seed_documents
from incimesh.core.models import RosterEntry, Settings
from tests.contract.aws import FakeS3Vectors
from tests.contract.harness import WordEmbeddings, WordRelevance
from tests.helpers import LOCAL_SOURCES, ROOT, current, events, local_runtime, simulator

REGION = "us-east-2"
TIMERS_DEAD = f"arn:aws:sqs:{REGION}:123456789012:incimesh-timers-dead"
INTAKE = "https://intake.example/api/intake"


def table(dynamodb: Any, name: str, keys: tuple[str, str] = ("pk", "sk")) -> None:
    dynamodb.create_table(
        TableName=name,
        KeySchema=[
            {"AttributeName": keys[0], "KeyType": "HASH"},
            {"AttributeName": keys[1], "KeyType": "RANGE"},
        ],
        AttributeDefinitions=[
            {"AttributeName": keys[0], "AttributeType": "S"},
            {"AttributeName": keys[1], "AttributeType": "S"},
        ],
        BillingMode="PAY_PER_REQUEST",
    )


def resources() -> AwsResources:
    dynamodb = boto3.client("dynamodb", region_name=REGION)
    table(dynamodb, "incimesh")
    table(dynamodb, "incimesh-sim")
    table(dynamodb, "incimesh-checkpoints", ("PK", "SK"))
    boto3.client("s3", region_name=REGION).create_bucket(
        Bucket="incimesh-data", CreateBucketConfiguration={"LocationConstraint": REGION}
    )
    sqs = boto3.client("sqs", region_name=REGION)
    queue = sqs.create_queue(
        QueueName="incimesh-jobs.fifo",
        Attributes={"FifoQueue": "true", "ContentBasedDeduplication": "true"},  # as deployed (#141)
    )["QueueUrl"]
    arn = sqs.get_queue_attributes(QueueUrl=queue, AttributeNames=["QueueArn"])["Attributes"]
    timers_dead = sqs.create_queue(QueueName="incimesh-timers-dead")["QueueUrl"]
    boto3.client("scheduler", region_name=REGION).create_schedule_group(Name="incimesh")
    return AwsResources(
        region=REGION,
        table="incimesh",
        sim_table="incimesh-sim",
        checkpoint_table="incimesh-checkpoints",
        bucket="incimesh-data",
        vector_bucket="incimesh-memory",
        vector_index="memory",
        jobs_queue_url=queue,
        jobs_queue_arn=arn["QueueArn"],
        schedule_group="incimesh",
        scheduler_role_arn="arn:aws:iam::123456789012:role/incimesh-scheduler",
        timers_dead_letter_arn=TIMERS_DEAD,
        dead_letter_queues=(timers_dead,),
        agent_runtime_arn="arn:aws:bedrock-agentcore:us-east-2:123456789012:runtime/incimesh",
        intake_url=INTAKE,
        key_provider="incimesh-openrouter",
        workload_name="incimesh-lambdas",
        ssm_prefix="/incimesh",
    )


@pytest.fixture
def runtime(monkeypatch: pytest.MonkeyPatch) -> Iterator[Runtime]:
    monkeypatch.delenv("AWS_PROFILE", raising=False)
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    monkeypatch.setattr(composition, "hosted_embeddings", lambda config: WordEmbeddings())
    monkeypatch.setattr(composition, "relevance_model", lambda name: WordRelevance())
    with mock_aws():
        config = Config(
            profile="aws",
            sources_file=LOCAL_SOURCES,
            scenarios_dir=ROOT / "scenarios",
            memory_dir=ROOT / "data",
            embedding_model="openrouter:amazon/titan-embed-text-v2",
            embedding_provider="amazon-bedrock",
            openrouter_api_key=SecretStr("test"),
            intake_token=SecretStr("intake-secret"),
            aws=resources(),
        )
        built = build(config)
        assert isinstance(built.retriever, S3VectorsRetriever)
        built.retriever.client = cast(Any, FakeS3Vectors())  # moto has no S3 Vectors queries
        for document in seed_documents(ROOT / "data"):
            built.retriever.add(document)
        built.settings.save(Settings(roster=(RosterEntry(name="Ana", email="ana@example.com"),)))
        yield built


def intake_over(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Routes the simulated sources' webhook calls to the app's intake route."""
    calls: list[str] = []

    def post(url: str, json: Any, headers: dict[str, str], timeout: float) -> Any:
        calls.append(url)
        return client.post(url.removeprefix("https://intake.example"), json=json, headers=headers)

    monkeypatch.setattr(composition.httpx, "post", post)
    return calls


def drain(runtime: Runtime) -> int:
    """Play the jobs Lambda and the agent: run each queued job until the queue is empty."""
    assert runtime.config.aws is not None
    sqs = boto3.client("sqs", region_name=REGION)
    ran = 0
    while True:
        found = sqs.receive_message(
            QueueUrl=runtime.config.aws.jobs_queue_url, MaxNumberOfMessages=10
        ).get("Messages", [])
        if not found:
            return ran
        for message in found:
            job = json.loads(message["Body"])
            if "job" in job:
                runtime.investigator.handle(job)
            else:
                runtime.run_job(job)
            sqs.delete_message(
                QueueUrl=runtime.config.aws.jobs_queue_url,
                ReceiptHandle=message["ReceiptHandle"],
            )
            ran += 1


def stream(runtime: Runtime, monkeypatch: pytest.MonkeyPatch) -> int:
    """Play the stream, Pipe and rules: hand each pending outbox item to the action adapter."""
    monkeypatch.setattr(aws_entry, "lambda_runtime", lambda: runtime)
    pending = runtime.store.pending_actions()
    for action in pending:
        image = {"data": {"S": action.model_dump_json()}, "source": {"S": action.source}}
        aws_entry.actions({"detail": {"dynamodb": {"NewImage": image}}}, None)
    return len(pending)


def test_a_scenario_runs_end_to_end_on_the_aws_adapters(
    runtime: Runtime, monkeypatch: pytest.MonkeyPatch
):
    client = TestClient(create_app(runtime, background=False))
    calls = intake_over(client, monkeypatch)

    launched = client.post("/api/scenarios/bad-deploy-checkout/launch")
    assert launched.status_code == 201
    incident_id = launched.json()["incident_id"]
    assert calls == [f"{INTAKE}/alertmanager"]
    assert drain(runtime) == 1

    awaiting = current(runtime, incident_id)
    assert awaiting.investigation_status == "awaiting_decision"
    assert awaiting.proposed_action is not None
    assert awaiting.proposed_action.name == "rollback_deploy"

    approved = client.post(
        f"/api/incidents/{incident_id}/decisions", json={"decision": "approve", "actor": "Ana"}
    )
    assert approved.status_code == 200
    drain(runtime)
    assert stream(runtime, monkeypatch) > 0

    assert simulator(runtime).state("checkout").live_version == "v1.4.1"
    assert [e.data["status"] for e in events(runtime, incident_id, "alert_action_result")]
    assert runtime.store.pending_actions() == []
    detail = client.get(f"/api/incidents/{incident_id}").json()
    assert "action_result" in [event["type"] for event in detail["events"]]


def test_the_intake_webhook_needs_its_token(runtime: Runtime):
    client = TestClient(create_app(runtime, background=False))
    assert client.post("/api/intake/cloudwatch-prod", json={}).status_code == 401
    wrong = {"Authorization": "Bearer nope"}
    assert client.post("/api/intake/cloudwatch-prod", json={}, headers=wrong).status_code == 401
    right = {"Authorization": "Bearer intake-secret"}
    assert client.post("/api/intake/nowhere", json={}, headers=right).status_code == 404


def test_later_alerts_and_timers_are_scheduled_in_eventbridge(
    runtime: Runtime, monkeypatch: pytest.MonkeyPatch
):
    client = TestClient(create_app(runtime, background=False))
    intake_over(client, monkeypatch)
    client.post("/api/scenarios/bad-deploy-checkout/launch")

    assert runtime.config.aws is not None
    scheduler = boto3.client("scheduler", region_name=REGION)
    names = [s["Name"] for s in scheduler.list_schedules(GroupName="incimesh")["Schedules"]]
    assert any(name.startswith("scenario-bad-deploy-checkout-1") for name in names)
    assert any(name.startswith("escalation-inc-") for name in names)
    assert any(name.startswith("watchdog-inc-") for name in names)  # the stuck-run sweeper (#144)


def test_a_timer_scheduler_cant_send_goes_to_the_dead_letter_queue(
    runtime: Runtime, monkeypatch: pytest.MonkeyPatch
):
    """Each schedule names the dead-letter queue and how long Scheduler keeps trying (#145)."""
    client = TestClient(create_app(runtime, background=False))
    intake_over(client, monkeypatch)
    client.post("/api/scenarios/bad-deploy-checkout/launch")

    scheduler = boto3.client("scheduler", region_name=REGION)
    for summary in scheduler.list_schedules(GroupName="incimesh")["Schedules"]:
        target = scheduler.get_schedule(Name=summary["Name"], GroupName="incimesh")["Target"]
        assert target.get("DeadLetterConfig") == {"Arn": TIMERS_DEAD}
        assert target.get("RetryPolicy") == SCHEDULE_RETRIES


def test_the_health_page_reads_the_dead_letter_queues(runtime: Runtime):
    client = TestClient(create_app(runtime, background=False))

    [check] = [
        c for c in client.get("/api/health/details").json()["checks"] if c["kind"] == "dead_letters"
    ]

    assert (check["status"], check["detail"]) == ("ok", "All 1 are empty.")


def deliver_schedules(runtime: Runtime, prefix: str) -> None:
    """Play EventBridge Scheduler: send each due schedule's message to the jobs queue as it does,
    with a message group but no deduplication ID."""
    assert runtime.config.aws is not None
    scheduler, sqs = boto3.client("scheduler", region_name=REGION), boto3.client("sqs", REGION)
    for summary in scheduler.list_schedules(GroupName="incimesh")["Schedules"]:
        if summary["Name"].startswith(prefix):
            target = scheduler.get_schedule(Name=summary["Name"], GroupName="incimesh")["Target"]
            sqs.send_message(
                QueueUrl=runtime.config.aws.jobs_queue_url,
                MessageBody=target["Input"],
                MessageGroupId=target["SqsParameters"]["MessageGroupId"],
            )


def test_a_scenarios_later_alert_arrives_through_the_schedule(
    runtime: Runtime, monkeypatch: pytest.MonkeyPatch
):
    """A schedule's message reaches the jobs queue and runs the scenario's later alert (#141)."""
    client = TestClient(create_app(runtime, background=False))
    intake_over(client, monkeypatch)
    monkeypatch.setattr(aws_entry, "lambda_runtime", lambda: runtime)
    client.post("/api/scenarios/bad-deploy-checkout/launch")
    [incident] = runtime.store.list_incidents()

    deliver_schedules(runtime, "scenario-bad-deploy-checkout-1")
    drain(runtime)

    sources = [ref.source for ref in current(runtime, incident.id).alerts]
    assert sources[1:] == ["legacy-monitor"]


def test_the_same_job_due_twice_is_two_messages(runtime: Runtime):
    """The jobs queue deduplicates by content, so each schedule's message names when it was due."""
    assert runtime.config.aws is not None
    scheduler = EventBridgeScheduler(
        boto3.client("scheduler", region_name=REGION),
        "incimesh",
        runtime.config.aws.jobs_queue_arn,
        runtime.config.aws.scheduler_role_arn,
    )
    job = {"scenario": "bad-deploy-checkout", "alert": "1"}
    scheduler.schedule("first", datetime(2026, 12, 4, 12, 0, tzinfo=UTC), job)
    scheduler.schedule("second", datetime(2026, 12, 4, 12, 4, tzinfo=UTC), job)

    client = boto3.client("scheduler", region_name=REGION)
    bodies = [
        client.get_schedule(Name=schedule_name(key), GroupName="incimesh")["Target"]["Input"]
        for key in ("first", "second")
    ]
    assert bodies[0] != bodies[1]
    assert [job_from(body) for body in bodies] == [job, job]


def test_jobs_run_investigations_on_the_agent(runtime: Runtime, monkeypatch: pytest.MonkeyPatch):
    sent: list[dict[str, str]] = []
    monkeypatch.setattr(aws_entry, "lambda_runtime", lambda: runtime)
    monkeypatch.setattr(aws_entry, "run_on_agent", lambda aws, job: sent.append(dict(job)))
    job = {"job": "investigate", "incident_id": "inc-1"}
    aws_entry.jobs({"Records": [{"body": json.dumps(job)}]}, None)
    assert sent == [job]
    assert len(aws_entry.session_id("inc-1")) >= 33


def test_lambdas_read_their_secrets(monkeypatch: pytest.MonkeyPatch):
    with mock_aws():
        monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
        monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
        ssm = boto3.client("ssm", region_name=REGION)
        ssm.put_parameter(Name="/incimesh/intake-token", Value="t-1", Type="SecureString")
        ssm.put_parameter(Name="/incimesh/slack-bot-token", Value="xoxb-1", Type="SecureString")
        ssm.put_parameter(Name="/incimesh/unrelated", Value="x", Type="String")

        class Identity:
            def get_resource_api_key(self, **request: str) -> dict[str, str]:
                assert request == {
                    "workloadIdentityToken": "token-1",
                    "resourceCredentialProviderName": "incimesh-openrouter",
                }
                return {"apiKey": "sk-or-1"}

        monkeypatch.setattr(aws_entry, "identity", lambda aws: Identity())
        aws = AwsResources.model_validate(
            {name: "x" for name in AwsResources.model_fields}
            | {"region": REGION, "key_provider": "incimesh-openrouter", "ssm_prefix": "/incimesh"}
        )
        config = aws_entry.with_secrets(Config(), aws, "token-1")

    assert config.openrouter_api_key == SecretStr("sk-or-1")
    assert config.intake_token == SecretStr("t-1")
    assert config.slack_bot_token == SecretStr("xoxb-1")
    assert config.slack_signing_secret is None


def test_seed_memory_is_added_on_aws_only(
    runtime: Runtime, tmp_path: Path, capsys: pytest.CaptureFixture[str]
):
    seed_memory(runtime, argparse.Namespace())
    assert "memory documents" in capsys.readouterr().out
    with pytest.raises(SystemExit, match="loads the seed memory at startup"):
        seed_memory(local_runtime(tmp_path), argparse.Namespace())


def test_seed_memory_removes_seed_documents_no_longer_in_the_files(
    runtime: Runtime, tmp_path: Path, capsys: pytest.CaptureFixture[str]
):
    everything = seed_documents(ROOT / "data")
    seed_memory(runtime, argparse.Namespace())
    for folder, name in [("runbooks", "checkout-overview.md"), ("incidents", "INC-2026-0114.md")]:
        (tmp_path / folder).mkdir()
        (tmp_path / folder / name).write_text((ROOT / "data" / folder / name).read_text())
    kept = seed_documents(tmp_path)
    smaller = replace(runtime, config=runtime.config.model_copy(update={"memory_dir": tmp_path}))
    capsys.readouterr()

    seed_memory(smaller, argparse.Namespace())

    out = capsys.readouterr().out
    assert f"added {len(kept)} memory documents, removed {len(everything) - len(kept)}" in out
    assert "removed INC-2026-0227" in out
    with pytest.raises(SystemExit, match="no seed memory"):
        empty = runtime.config.model_copy(update={"memory_dir": tmp_path / "missing"})
        seed_memory(replace(runtime, config=empty), argparse.Namespace())
