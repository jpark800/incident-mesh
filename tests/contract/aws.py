"""The AWS implementations for the contract suites.

By default they run against moto, which fakes the AWS APIs in memory, so `npm run check` needs no
AWS account. With `INCIMESH_CONTRACT_AWS=1` they run against the AWS account and region the
environment names (`AWS_PROFILE`, `AWS_REGION`): each test creates its own tables, buckets and
schedule group, and the run deletes them at the end.

moto doesn't implement S3 Vectors queries, so against moto the retriever uses `FakeS3Vectors`,
which follows the documented filter and distance rules; the run against AWS checks the real one.
"""

import json
import math
import os
import time
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast

import boto3
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph_checkpoint_aws import DynamoDBSaver

from incimesh.adapters.aws.dynamodb import DynamoEventStore, DynamoSettingsStore, Table
from incimesh.adapters.aws.jobs import EventBridgeScheduler
from incimesh.adapters.aws.s3 import S3BlobStore
from incimesh.adapters.aws.sim import DynamoServiceStates, DynamoSimSystem
from incimesh.adapters.aws.vectors import DOCUMENT, S3VectorsRetriever
from incimesh.adapters.local.inbox import InboxNotifier
from incimesh.adapters.local.simulator import Simulator, scenario_time
from incimesh.app.composition import service_tools
from incimesh.app.config import load_sources
from incimesh.core.approvals import use_action_approval
from incimesh.core.models import ProposedAction
from incimesh.core.scenario import load_scenario
from incimesh.sources.sim_alertmanager import SimAlertmanager
from incimesh.sources.sim_legacy_monitor import SimLegacyMonitor
from incimesh.sources.sim_system import SimSource
from tests.contract.harness import (
    ALERTS,
    AT,
    ActionHarness,
    CheckpointerHarness,
    IntakeHarness,
    NotifierHarness,
    SchedulerHarness,
    ToolServerHarness,
    WordEmbeddings,
    WordRelevance,
)

REAL = os.environ.get("INCIMESH_CONTRACT_AWS") == "1"
REGION = os.environ.get("AWS_REGION", "us-east-2") if REAL else "us-east-2"
ROOT = Path(__file__).resolve().parent.parent.parent


@dataclass
class Created:
    """What a run against AWS created, to delete at the end."""

    tables: list[str] = field(default_factory=list[str])
    buckets: list[str] = field(default_factory=list[str])
    vector_buckets: list[tuple[str, str]] = field(default_factory=list[tuple[str, str]])
    schedule_groups: list[str] = field(default_factory=list[str])
    queues: list[str] = field(default_factory=list[str])
    roles: list[str] = field(default_factory=list[str])


CREATED = Created()


def name(kind: str) -> str:
    return f"incimesh-contract-{kind}-{uuid.uuid4().hex[:10]}"


def client(service: str) -> Any:
    return boto3.client(service, region_name=REGION)


def new_table(keys: tuple[str, str] = ("pk", "sk")) -> str:
    table = name("table")
    dynamodb = client("dynamodb")
    dynamodb.create_table(
        TableName=table,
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
    dynamodb.get_waiter("table_exists").wait(TableName=table)
    CREATED.tables.append(table)
    return table


def new_bucket() -> str:
    bucket = name("bucket")
    location = {} if REGION == "us-east-1" else {"LocationConstraint": REGION}
    client("s3").create_bucket(Bucket=bucket, CreateBucketConfiguration=location)
    CREATED.buckets.append(bucket)
    return bucket


def dynamo_table() -> Table:
    return Table(client("dynamodb"), new_table())


def dynamo_event_store(_: Path) -> DynamoEventStore:
    return DynamoEventStore(dynamo_table())


def dynamo_settings_store(_: Path) -> DynamoSettingsStore:
    return DynamoSettingsStore(dynamo_table())


def s3_blob_store(_: Path) -> S3BlobStore:
    return S3BlobStore(client("s3"), new_bucket())


def dynamo_inbox_notifier(tmp: Path) -> NotifierHarness:
    store = dynamo_event_store(tmp)

    def pages() -> list[tuple[str, str | None]]:
        return [(e.incident_id, e.data["to"]) for e in store.events("inc-1") if e.type == "page"]

    return NotifierHarness(InboxNotifier(store), pages)


def dynamo_checkpointer(_: Path) -> CheckpointerHarness:
    table, bucket = new_table(("PK", "SK")), new_bucket()

    def open_saver() -> BaseCheckpointSaver[Any]:
        return DynamoDBSaver(
            table_name=table,
            region_name=REGION,
            s3_offload_config={"bucket_name": bucket},
            consistent_read=True,
        )

    return CheckpointerHarness(open_saver)


def scheduler_role() -> str:
    """The role EventBridge Scheduler sends jobs with; moto accepts any ARN."""
    if not REAL:
        return "arn:aws:iam::123456789012:role/incimesh-scheduler"
    role = name("role")
    iam = client("iam")
    trust = {
        "Version": "2012-10-17",
        "Statement": [
            {
                "Effect": "Allow",
                "Action": "sts:AssumeRole",
                "Principal": {"Service": "scheduler.amazonaws.com"},
            }
        ],
    }
    arn = iam.create_role(RoleName=role, AssumeRolePolicyDocument=json.dumps(trust))["Role"]["Arn"]
    CREATED.roles.append(role)
    time.sleep(10)  # IAM roles take a few seconds to be usable
    return arn


def eventbridge_scheduler(_: Path) -> SchedulerHarness:
    group = name("group")
    scheduler = client("scheduler")
    scheduler.create_schedule_group(Name=group)
    CREATED.schedule_groups.append(group)
    sqs = client("sqs")
    queue = sqs.create_queue(
        QueueName=f"{name('queue')}.fifo",
        Attributes={"FifoQueue": "true", "ContentBasedDeduplication": "true"},
    )["QueueUrl"]
    CREATED.queues.append(queue)
    arn = sqs.get_queue_attributes(QueueUrl=queue, AttributeNames=["QueueArn"])["Attributes"][
        "QueueArn"
    ]
    adapter = EventBridgeScheduler(scheduler, group, arn, scheduler_role())

    def run_due(now: datetime) -> list[dict[str, str]]:
        """Stands in for EventBridge Scheduler's clock: runs the schedules due at `now`."""
        due: list[tuple[datetime, dict[str, str]]] = []
        for summary in scheduler.list_schedules(GroupName=group)["Schedules"]:
            found = scheduler.get_schedule(Name=summary["Name"], GroupName=group)
            at = datetime.fromisoformat(found["ScheduleExpression"][3:-1]).replace(tzinfo=UTC)
            if at <= now:
                due.append((at, json.loads(found["Target"]["Input"])))
                scheduler.delete_schedule(Name=summary["Name"], GroupName=group)
        return [payload for _, payload in sorted(due, key=lambda pair: pair[0])]

    return SchedulerHarness(adapter, run_due)


class FakeS3Vectors:
    """The part of the S3 Vectors API the retriever uses: cosine distance, and the `$and`, `$eq`
    and `$in` filters, where `$eq` on a list matches any element (as documented, 2026-12-03)."""

    def __init__(self) -> None:
        self.vectors: dict[str, tuple[list[float], dict[str, Any]]] = {}

    def put_vectors(self, vectorBucketName: str, indexName: str, vectors: list[Any]) -> None:
        for vector in vectors:
            self.vectors[vector["key"]] = (vector["data"]["float32"], vector["metadata"])

    def query_vectors(self, **request: Any) -> dict[str, Any]:
        query = request["queryVector"]["float32"]
        hits = [
            {"key": key, "metadata": metadata, "distance": 1 - cosine(query, vector)}
            for key, (vector, metadata) in self.vectors.items()
            if matches(request["filter"], metadata)
        ]
        return {"vectors": sorted(hits, key=lambda hit: hit["distance"])[: request["topK"]]}


def cosine(a: list[float], b: list[float]) -> float:
    norm = math.hypot(*a) * math.hypot(*b)
    return sum(x * y for x, y in zip(a, b, strict=True)) / norm if norm else 0.0


def matches(rule: dict[str, Any], metadata: dict[str, Any]) -> bool:
    if "$and" in rule:
        return all(matches(part, metadata) for part in rule["$and"])
    ((name, condition),) = rule.items()
    value = metadata.get(name)
    values = value if isinstance(value, list) else [value]
    if "$eq" in condition:
        return condition["$eq"] in values
    return any(v in condition["$in"] for v in values)


def s3_vectors_retriever(_: Path) -> S3VectorsRetriever:
    if not REAL:
        fake = cast(Any, FakeS3Vectors())
        return S3VectorsRetriever(fake, "bucket", "memory", WordEmbeddings(), WordRelevance)
    vectors = client("s3vectors")
    bucket = name("vectors")
    vectors.create_vector_bucket(vectorBucketName=bucket)
    vectors.create_index(
        vectorBucketName=bucket,
        indexName="memory",
        dataType="float32",
        dimension=1024,
        distanceMetric="cosine",
        metadataConfiguration={"nonFilterableMetadataKeys": [DOCUMENT]},
    )
    CREATED.vector_buckets.append((bucket, "memory"))
    return S3VectorsRetriever(vectors, bucket, "memory", WordEmbeddings(), WordRelevance)


def sim_table() -> Table:
    return Table(client("dynamodb"), new_table())


def dynamo_simulated[S: SimSource](cls: type[S]) -> S:
    return cls("source-1", DynamoSimSystem(sim_table(), "source-1"), lambda action: False)


def dynamo_sim_alertmanager_intake(_: Path) -> IntakeHarness:
    sim = dynamo_simulated(SimAlertmanager)
    alert = ALERTS[SimAlertmanager]
    return IntakeHarness(
        sim,
        sim.fire(alert, "checkout", AT),
        sim.fire(alert, "checkout", AT + timedelta(minutes=5), "resolved"),
    )


def dynamo_sim_legacy_monitor_intake(_: Path) -> IntakeHarness:
    sim = dynamo_simulated(SimLegacyMonitor)
    alert = ALERTS[SimLegacyMonitor]
    return IntakeHarness(
        sim,
        sim.fire(alert, "checkout", AT),
        sim.fire(alert, "checkout", AT + timedelta(minutes=5), "resolved"),
    )


def dynamo_sim_alertmanager_actions(_: Path) -> ActionHarness:
    sim = dynamo_simulated(SimAlertmanager)
    return ActionHarness(sim, sim.system.applied)


def dynamo_sim_legacy_monitor_actions(_: Path) -> ActionHarness:
    sim = dynamo_simulated(SimLegacyMonitor)
    return ActionHarness(sim, sim.system.applied)


def dynamo_tool_servers(_: Path) -> ToolServerHarness:
    store = DynamoEventStore(dynamo_table())
    simulator = Simulator(DynamoServiceStates(sim_table()), ROOT / "scenarios")
    loaded = load_scenario(ROOT / "scenarios" / "bad-deploy-checkout.yaml")
    simulator.start(loaded, scenario_time(loaded))

    def check(incident_id: str, action: ProposedAction, approval_id: str) -> bool:
        return use_action_approval(store, approval_id, incident_id, action, AT)

    catalog = load_sources(ROOT / "config" / "local" / "sources.yaml")
    tools = service_tools(catalog, simulator, check)["checkout"]
    return ToolServerHarness(tools, store, lambda: simulator.state("checkout").live_version)


def delete_created() -> Iterator[None]:
    """After a run against AWS, delete what it created."""
    yield
    if not REAL:
        return
    for table in CREATED.tables:
        client("dynamodb").delete_table(TableName=table)
    s3 = client("s3")
    for bucket in CREATED.buckets:
        for page in s3.get_paginator("list_object_versions").paginate(Bucket=bucket):
            for version in page.get("Versions", []):
                s3.delete_object(Bucket=bucket, Key=version["Key"], VersionId=version["VersionId"])
        s3.delete_bucket(Bucket=bucket)
    for bucket, index in CREATED.vector_buckets:
        client("s3vectors").delete_index(vectorBucketName=bucket, indexName=index)
        client("s3vectors").delete_vector_bucket(vectorBucketName=bucket)
    for group in CREATED.schedule_groups:
        client("scheduler").delete_schedule_group(Name=group)
    for queue in CREATED.queues:
        client("sqs").delete_queue(QueueUrl=queue)
    for role in CREATED.roles:
        client("iam").delete_role(RoleName=role)


AWS_IMPLEMENTATIONS: dict[str, list[Callable[[Path], Any]]] = {
    "event_store": [dynamo_event_store],
    "settings_store": [dynamo_settings_store],
    "blob_store": [s3_blob_store],
    "retriever": [s3_vectors_retriever],
    "checkpointer": [dynamo_checkpointer],
    "tool_servers": [dynamo_tool_servers],
    "scheduler": [eventbridge_scheduler],
    "notifier": [dynamo_inbox_notifier],
    "intake": [dynamo_sim_alertmanager_intake, dynamo_sim_legacy_monitor_intake],
    "action_adapter": [dynamo_sim_alertmanager_actions, dynamo_sim_legacy_monitor_actions],
}
"""The AWS implementation of each port, by the port's name in `IMPLEMENTATIONS`."""
