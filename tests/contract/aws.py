"""The AWS implementations for the contract suites.

By default they run against moto, which fakes the AWS APIs in memory, so `npm run check` needs no
AWS account. With `INCIMESH_CONTRACT_AWS=1` they run against the AWS account and region the
environment names (`AWS_PROFILE`, `AWS_REGION`): each test creates its own tables, buckets and
schedule group, and each test process deletes what its tests created when it ends. `make
contract-aws` runs 4 such processes with pytest-xdist (#181).

moto doesn't implement S3 Vectors queries, so against moto the retriever uses `FakeS3Vectors`,
which follows the documented filter and distance rules; the run against AWS checks the real one.
"""

import io
import json
import math
import os
import threading
import time
import uuid
import zipfile
from collections.abc import Callable, Iterator, Mapping
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast
from unittest.mock import patch

import anyio
import boto3
import httpx
from botocore.exceptions import ClientError
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph_checkpoint_aws import DynamoDBSaver
from mcp.server.context import ServerRequestContext
from mcp.server.lowlevel import Server as LowLevelServer
from mcp.server.mcpserver import MCPServer
from mcp.types import (
    CallToolRequestParams,
    CallToolResult,
    ListToolsResult,
    PaginatedRequestParams,
    Tool,
)

from incimesh.adapters.aws.demo import DemoClients, DemoEnvironment, DemoService
from incimesh.adapters.aws.dynamodb import (
    DynamoEventStore,
    DynamoLaunchQuota,
    DynamoSettingsStore,
    Table,
)
from incimesh.adapters.aws.gateway import SEPARATOR
from incimesh.adapters.aws.jobs import EventBridgeScheduler, SqsDeadLetters, job_from
from incimesh.adapters.aws.s3 import S3BlobStore
from incimesh.adapters.aws.sim import DynamoServiceStates, DynamoSimSystem
from incimesh.adapters.aws.vectors import DOCUMENT, S3VectorsRetriever
from incimesh.adapters.local.inbox import InboxNotifier
from incimesh.adapters.local.simulator import Simulator, scenario_time
from incimesh.app.aws.lambdas import by_tool, tool_result
from incimesh.app.composition import (
    gateway_service_tools,
    gateway_targets,
    service_tools,
    tool_servers,
)
from incimesh.app.config import SourcesFile, load_sources
from incimesh.core.approvals import use_action_approval
from incimesh.core.models import ProposedAction, utc_now
from incimesh.core.scenario import load_scenario
from incimesh.demo import legacy_monitor as monitor_lambda
from incimesh.sources.cloudwatch import CloudWatchSource
from incimesh.sources.sim_alertmanager import SimAlertmanager
from incimesh.sources.sim_legacy_monitor import SimLegacyMonitor
from incimesh.sources.sim_legacy_monitor.remote import Endpoint, LegacyMonitorApi
from incimesh.sources.sim_system import SimSource
from tests.contract.harness import (
    ALERTS,
    AT,
    ActionHarness,
    CheckpointerHarness,
    DeadLettersHarness,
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
    functions: list[str] = field(default_factory=list[str])
    log_groups: list[str] = field(default_factory=list[str])
    parameters: list[str] = field(default_factory=list[str])
    alarms: list[str] = field(default_factory=list[str])


CREATED = Created()

# Against AWS, one role of each kind serves a test process's whole run, since a new role needs
# about 10 seconds before a service can use it. Against moto, each test has its own fake account,
# so each makes its own.
ROLES: dict[str, str] = {}

# boto3's `table_exists` waiter looks every 20 seconds, and a new on-demand table is usually ready
# within a few, so each table cost a test about 20 seconds against AWS (measured 2026-12-10).
TABLE_READY = {"Delay": 1, "MaxAttempts": 120}

# A new IAM role can take longer than the 10 seconds waited for it to reach every service: in a
# Deploy on 2026-12-10, EventBridge Scheduler refused one that was 10 seconds old. Against AWS, the
# calls that hand a new role to a service retry while the service can't use it yet.
ROLE_SPREAD_SECONDS = 60


def until_role_works(call: Callable[..., Any], code: str, phrase: str) -> Callable[..., Any]:
    """`call`, retried every 2 seconds for up to `ROLE_SPREAD_SECONDS` while it fails with the
    error `code` and a message holding `phrase`."""

    def again(**request: Any) -> Any:
        deadline = time.monotonic() + ROLE_SPREAD_SECONDS
        while True:
            try:
                return call(**request)
            except ClientError as error:
                found = error.response.get("Error", {})
                spreading = found.get("Code") == code and phrase in found.get("Message", "")
                if not spreading or time.monotonic() >= deadline:
                    raise
            time.sleep(2)

    return again


def scheduler_client() -> Any:
    """EventBridge Scheduler's client; against AWS, it retries a schedule whose new role it
    can't assume yet."""
    scheduler = client("scheduler")
    if REAL:
        phrase = "must allow AWS EventBridge Scheduler to assume the role"
        for method in ("create_schedule", "update_schedule"):
            retried = until_role_works(getattr(scheduler, method), "ValidationException", phrase)
            setattr(scheduler, method, retried)
    return scheduler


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
    dynamodb.get_waiter("table_exists").wait(TableName=table, WaiterConfig=TABLE_READY)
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


# moto checks a transaction's conditions and applies its writes without a lock, so two
# transactions at once can both pass a condition that only one should: the concurrency test failed
# about one run in six. DynamoDB isolates them, cancelling one of two that conflict, as
# `make contract-aws` saw on 2026-12-04 (#143). Against moto, transactions run one at a time to
# match; against AWS, the tests rely on DynamoDB's own isolation.
MOTO_TRANSACTIONS = threading.Lock()


def dynamo_launch_quota(_: Path) -> DynamoLaunchQuota:
    dynamodb = client("dynamodb")
    if not REAL:
        write = dynamodb.transact_write_items

        def one_at_a_time(**request: Any) -> Any:
            with MOTO_TRANSACTIONS:
                return write(**request)

        dynamodb.transact_write_items = one_at_a_time
    return DynamoLaunchQuota(Table(dynamodb, new_table()))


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
    if "scheduler" in ROLES:
        return ROLES["scheduler"]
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
    ROLES["scheduler"] = arn
    return arn


def sqs_dead_letters(_: Path) -> DeadLettersHarness:
    """A FIFO queue and a standard one, as deployed: the jobs queue's, and the timers', alarm
    notifications' and actions' (#145)."""
    sqs = client("sqs")
    jobs = sqs.create_queue(QueueName=f"{name('dead')}.fifo", Attributes={"FifoQueue": "true"})
    timers = sqs.create_queue(QueueName=name("dead"))
    urls = [jobs["QueueUrl"], timers["QueueUrl"]]
    CREATED.queues.extend(urls)
    by_name = {url.rsplit("/", 1)[-1]: url for url in urls}

    def put(queue: str) -> None:
        fifo = {"MessageGroupId": "dead", "MessageDeduplicationId": uuid.uuid4().hex}
        sqs.send_message(
            QueueUrl=by_name[queue], MessageBody="{}", **(fifo if queue.endswith(".fifo") else {})
        )

    return DeadLettersHarness(SqsDeadLetters(sqs, urls), list(by_name), put)


def eventbridge_scheduler(_: Path) -> SchedulerHarness:
    group = name("group")
    scheduler = scheduler_client()
    scheduler.create_schedule_group(Name=group)
    CREATED.schedule_groups.append(group)
    sqs = client("sqs")
    queue = sqs.create_queue(
        QueueName=f"{name('queue')}.fifo",
        Attributes={"FifoQueue": "true", "ContentBasedDeduplication": "true"},  # as deployed
    )["QueueUrl"]
    CREATED.queues.append(queue)
    arn = sqs.get_queue_attributes(QueueUrl=queue, AttributeNames=["QueueArn"])["Attributes"][
        "QueueArn"
    ]
    dead = sqs.create_queue(QueueName=name("dead"))["QueueUrl"]  # standard, as deployed (#145)
    CREATED.queues.append(dead)
    dead_arn = sqs.get_queue_attributes(QueueUrl=dead, AttributeNames=["QueueArn"])["Attributes"][
        "QueueArn"
    ]
    adapter = EventBridgeScheduler(scheduler, group, arn, scheduler_role(), dead_arn)

    def run_due(now: datetime) -> list[dict[str, str]]:
        """Stands in for EventBridge Scheduler's clock: runs the schedules due at `now`."""
        due: list[tuple[datetime, dict[str, str]]] = []
        for summary in scheduler.list_schedules(GroupName=group)["Schedules"]:
            found = scheduler.get_schedule(Name=summary["Name"], GroupName=group)
            at = datetime.fromisoformat(found["ScheduleExpression"][3:-1]).replace(tzinfo=UTC)
            if at <= now:
                due.append((at, job_from(found["Target"]["Input"])))
                scheduler.delete_schedule(Name=summary["Name"], GroupName=group)
        return [payload for _, payload in sorted(due, key=lambda pair: pair[0])]

    return SchedulerHarness(adapter, run_due)


class FakeS3Vectors:
    """The part of the S3 Vectors API the retriever uses: cosine distance, and the `$and`, `$eq`
    and `$in` filters, where `$eq` on a list matches any element (as documented, 2026-12-03).
    Listing returns pages of two, so the tests cover paging."""

    PAGE = 2

    def __init__(self) -> None:
        self.vectors: dict[str, tuple[list[float], dict[str, Any]]] = {}

    def put_vectors(self, vectorBucketName: str, indexName: str, vectors: list[Any]) -> None:
        assert 1 <= len(vectors) <= 500
        for vector in vectors:
            self.vectors[vector["key"]] = (vector["data"]["float32"], vector["metadata"])

    def delete_vectors(self, vectorBucketName: str, indexName: str, keys: list[str]) -> None:
        assert 1 <= len(keys) <= 500
        for key in keys:
            self.vectors.pop(key, None)

    def list_vectors(self, **request: Any) -> dict[str, Any]:
        keys = sorted(self.vectors)
        start = int(request.get("nextToken", 0))
        page = [
            {
                "key": key,
                **({"metadata": self.vectors[key][1]} if request["returnMetadata"] else {}),
            }
            for key in keys[start : start + self.PAGE]
        ]
        more = start + self.PAGE < len(keys)
        return {"vectors": page, **({"nextToken": str(start + self.PAGE)} if more else {})}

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


def alarm_notification(alarm: dict[str, Any], state: str, at: datetime) -> dict[str, Any]:
    """The message an alarm sends its SNS topic when its state changes."""
    return {
        "AlarmName": alarm["AlarmName"],
        "AlarmArn": alarm["AlarmArn"],
        "NewStateValue": state,
        "NewStateReason": "Threshold Crossed: 1 datapoint [0.17] was greater than 0.05",
        "StateChangeTime": at.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "+0000",
        "OldStateValue": "OK" if state == "ALARM" else "ALARM",
        "Trigger": {
            "MetricName": alarm["MetricName"],
            "Namespace": alarm["Namespace"],
            "Statistic": "AVERAGE",
            "Dimensions": [{"value": d["Value"], "name": d["Name"]} for d in alarm["Dimensions"]],
            "Period": alarm["Period"],
            "EvaluationPeriods": alarm["EvaluationPeriods"],
            "ComparisonOperator": alarm["ComparisonOperator"],
            "Threshold": alarm["Threshold"],
        },
    }


def new_alarm(prefix: str, service: str, metric: str, threshold: float) -> dict[str, Any]:
    alarm = f"{prefix}{service}-{metric}"
    cloudwatch = client("cloudwatch")
    cloudwatch.put_metric_alarm(
        AlarmName=alarm,
        Namespace=name("namespace"),
        MetricName=metric,
        Dimensions=[{"Name": "Service", "Value": service}],
        Statistic="Average",
        Period=60,
        EvaluationPeriods=1,
        Threshold=threshold,
        ComparisonOperator="GreaterThanThreshold",
        TreatMissingData="ignore",
    )
    CREATED.alarms.append(alarm)
    return cloudwatch.describe_alarms(AlarmNames=[alarm])["MetricAlarms"][0]


def cloudwatch_source() -> tuple[CloudWatchSource, dict[str, Any]]:
    prefix = name("alarm") + "-"
    alarm = new_alarm(prefix, "checkout", "error_rate", 0.05)
    ledger = DynamoSimSystem(sim_table(), "source-1")
    return CloudWatchSource(
        "source-1", ledger, client("cloudwatch"), prefix, lambda a: False
    ), alarm


def cloudwatch_intake(_: Path) -> IntakeHarness:
    source, alarm = cloudwatch_source()
    return IntakeHarness(
        source,
        alarm_notification(alarm, "ALARM", AT),
        alarm_notification(alarm, "OK", AT + timedelta(minutes=5)),
    )


def cloudwatch_actions(_: Path) -> ActionHarness:
    source = cloudwatch_source()[0]
    return ActionHarness(source, source.ledger.applied)


@dataclass
class LegacyMonitor:
    """The legacy monitor's Lambda (#140), run in this process behind a stand-in for its function
    URL, on its own table. Its webhooks are kept in `sent` instead of going to intake."""

    url: str
    key: str
    environment: dict[str, str]
    sent: list[dict[str, Any]] = field(default_factory=list[dict[str, Any]])

    def call(
        self, method: str, path: str, body: Any = None, key: str | None = None
    ) -> dict[str, Any]:
        """What the Lambda answers a request to its function URL."""
        event = {
            "rawPath": path,
            "requestContext": {
                "http": {"method": method},
                "domainName": self.url.removeprefix("https://"),
            },
            "headers": {"authorization": f"Bearer {self.key if key is None else key}"},
            "body": None if body is None else json.dumps(body),
        }
        with (
            patch.dict(os.environ, self.environment),
            patch.object(monitor_lambda, "send_webhook", self.sent.append),
        ):
            return monitor_lambda.handler(event, None)

    def transport(self) -> httpx.MockTransport:
        def answer(request: httpx.Request) -> httpx.Response:
            key = request.headers.get("Authorization", "").removeprefix("Bearer ")
            body = json.loads(request.content) if request.content else None
            found = self.call(request.method, request.url.path, body, key)
            return httpx.Response(
                found["statusCode"], headers=found["headers"], content=found["body"]
            )

        return httpx.MockTransport(answer)


def legacy_monitor() -> LegacyMonitor:
    """The legacy monitor as the demo-env stack makes it: a table, an API key and a webhook."""
    key, key_parameter, token_parameter = uuid.uuid4().hex, name("key"), name("intake-token")
    ssm = client("ssm")
    ssm.put_parameter(Name=key_parameter, Value=key, Type="SecureString")
    ssm.put_parameter(Name=token_parameter, Value="intake-token", Type="SecureString")
    CREATED.parameters += [key_parameter, token_parameter]
    url = "https://legacy-monitor.example"
    environment = {
        "TABLE": new_table(),
        "KEY_PARAMETER": key_parameter,
        "WEBHOOK_URL": "https://incimesh.example/api/intake/legacy-monitor",
        "WEBHOOK_TOKEN_PARAMETER": token_parameter,
        "AWS_DEFAULT_REGION": REGION,
    }
    return LegacyMonitor(url, key, environment)


def legacy_monitor_api(monitor: LegacyMonitor) -> LegacyMonitorApi:
    return LegacyMonitorApi(
        "source-1",
        DynamoSimSystem(sim_table(), "source-1"),
        lambda: Endpoint(monitor.url, monitor.key),
        lambda action: False,
        http=httpx.Client(transport=monitor.transport()),
    )


def legacy_monitor_api_intake(_: Path) -> IntakeHarness:
    monitor = legacy_monitor()
    source = legacy_monitor_api(monitor)
    alert = ALERTS[SimLegacyMonitor]
    source.fire(alert, "checkout", AT)
    check = {"check": alert.check, "service": "checkout"}
    resolved = check | {"state": "OK", "at": (AT + timedelta(minutes=5)).isoformat()}
    monitor.call("POST", f"/api/checks/chk-{alert.check}/state", resolved)
    return IntakeHarness(source, monitor.sent[0], monitor.sent[1])


def legacy_monitor_api_actions(_: Path) -> ActionHarness:
    source = legacy_monitor_api(legacy_monitor())
    return ActionHarness(source, source.ledger.applied)


def lambda_role() -> str:
    """A role the demo service's functions run as; moto only needs it to exist."""
    if REAL and "lambda" in ROLES:
        return ROLES["lambda"]
    role = name("role")
    iam = client("iam")
    trust = {
        "Version": "2012-10-17",
        "Statement": [
            {
                "Effect": "Allow",
                "Action": "sts:AssumeRole",
                "Principal": {"Service": "lambda.amazonaws.com"},
            }
        ],
    }
    arn = iam.create_role(RoleName=role, AssumeRolePolicyDocument=json.dumps(trust))["Role"]["Arn"]
    CREATED.roles.append(role)
    if REAL:
        iam.attach_role_policy(
            RoleName=role,
            PolicyArn="arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole",
        )
        time.sleep(10)  # IAM roles take a few seconds to be usable
        ROLES["lambda"] = arn
    return arn


def demo_zip() -> bytes:
    """The demo environment's own code, as `infra/package.sh` zips it."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for module in ("checkout", "traffic"):
            archive.write(ROOT / "incimesh" / "demo" / f"{module}.py", f"{module}.py")
    return buffer.getvalue()


def new_function(
    role: str, handler: str, variables: dict[str, str], function: str | None = None
) -> dict[str, Any]:
    """A function of the demo code. Lambda makes its log group when it first runs, if the test
    hasn't, so the cleanup deletes that too."""
    function = function or name("function")
    create = client("lambda").create_function
    if REAL:
        create = until_role_works(
            create, "InvalidParameterValueException", "cannot be assumed by Lambda"
        )
    created = create(
        FunctionName=function,
        Runtime="python3.12",
        Architectures=["arm64"],
        Role=role,
        Handler=handler,
        Code={"ZipFile": demo_zip()},
        Environment={"Variables": variables},
    )
    CREATED.functions.append(function)
    if f"/aws/lambda/{function}" not in CREATED.log_groups:
        CREATED.log_groups.append(f"/aws/lambda/{function}")
    client("lambda").get_waiter("function_active_v2").wait(FunctionName=function)
    return cast(dict[str, Any], created)


def demo_environment() -> DemoEnvironment:
    """A demo environment as the demo-env stack makes it, with its own names."""
    bucket = new_bucket()
    function, flags, namespace = name("checkout"), name("flags"), name("namespace")
    group = f"/aws/lambda/{function}"  # the function's own, where its requests' lines go
    client("ssm").put_parameter(Name=flags, Value="{}", Type="String")
    CREATED.parameters.append(flags)
    client("logs").create_log_group(logGroupName=group)
    CREATED.log_groups.append(group)
    role = lambda_role()
    variables = {
        "VERSION": "v0",
        "PLAY_BUCKET": bucket,
        "PLAY_KEY": "demo/checkout.json",
        "FLAGS_PARAMETER": flags,
    }
    checkout = new_function(role, "checkout.handler", variables, function)
    lambdas = client("lambda")
    first = lambdas.publish_version(FunctionName=checkout["FunctionName"])["Version"]
    lambdas.create_alias(FunctionName=checkout["FunctionName"], Name="live", FunctionVersion=first)
    traffic = new_function(
        role,
        "traffic.handler",
        {"CHECKOUT_FUNCTION": checkout["FunctionName"], "CHECKOUT_ALIAS": "live"},
    )
    return DemoEnvironment(
        service="checkout",
        function=checkout["FunctionName"],
        alias="live",
        flags_parameter=flags,
        log_group=group,
        namespace=namespace,
        play_bucket=bucket,
        play_key="demo/checkout.json",
        traffic_function_arn=traffic["FunctionArn"],
        traffic_role_arn=scheduler_role(),
    )


def demo_service(environment: DemoEnvironment) -> DemoService:
    group = name("group")
    client("scheduler").create_schedule_group(Name=group)
    CREATED.schedule_groups.append(group)
    clients = DemoClients(
        lambdas=client("lambda"),
        ssm=client("ssm"),
        cloudwatch=client("cloudwatch"),
        logs=client("logs"),
        s3=client("s3"),
        scheduler=scheduler_client(),
    )
    return DemoService(clients, sim_table(), ROOT / "scenarios", lambda: environment, group)


def demo_tool_servers(_: Path) -> ToolServerHarness:
    """The tools on the demo service, after launching bad-deploy-checkout on it. Against AWS,
    CloudWatch takes a while to show new metrics and log lines, so this waits for them."""
    store = DynamoEventStore(dynamo_table())
    service = demo_service(demo_environment())
    service.start(load_scenario(ROOT / "scenarios" / "bad-deploy-checkout.yaml"), utc_now())
    deadline = time.monotonic() + 300
    while REAL and time.monotonic() < deadline:
        try:
            if service.metrics("checkout", "error_rate") and service.logs("checkout"):
                break
        except LookupError:
            pass
        time.sleep(10)

    def check(incident_id: str, action: ProposedAction, approval_id: str) -> bool:
        return use_action_approval(store, approval_id, incident_id, action, AT)

    catalog = load_sources(ROOT / "config" / "aws" / "sources.yaml")
    tools = service_tools(catalog, service, check)["checkout"]
    return ToolServerHarness(tools, store, lambda: service.live_version("checkout"))


def fake_gateway(
    catalog: SourcesFile, servers: Mapping[str, MCPServer[Any]]
) -> LowLevelServer[Any]:
    """AgentCore Gateway as the spike found it (checked 2026-12-04): each target's tools listed as
    `<target>___<tool>`, and the tools Lambda's MCP result passed on unchanged."""
    targets = gateway_targets(catalog)

    async def list_tools(
        context: ServerRequestContext[Any], params: PaginatedRequestParams | None
    ) -> ListToolsResult:
        return ListToolsResult(
            tools=[
                Tool(
                    name=f"{target}{SEPARATOR}{tool['name']}",
                    description=tool["description"],
                    input_schema=tool["inputSchema"],
                )
                for target, tools in targets.items()
                for tool in tools
            ]
        )

    async def call_tool(
        context: ServerRequestContext[Any], params: CallToolRequestParams
    ) -> CallToolResult:
        name, arguments = params.name.partition(SEPARATOR)[2], dict(params.arguments or {})
        result = await anyio.to_thread.run_sync(lambda: tool_result(servers, name, arguments))
        return CallToolResult.model_validate(result)

    return LowLevelServer("gateway", on_list_tools=list_tools, on_call_tool=call_tool)


def gateway_tool_servers(_: Path) -> ToolServerHarness:
    """The tools through the Gateway: the agent's Gateway client, a fake Gateway, and the tools
    Lambda's servers, around the simulator in DynamoDB."""
    store = DynamoEventStore(dynamo_table())
    simulator = Simulator(DynamoServiceStates(sim_table()), ROOT / "scenarios")
    loaded = load_scenario(ROOT / "scenarios" / "bad-deploy-checkout.yaml")
    simulator.start(loaded, scenario_time(loaded))

    def check(incident_id: str, action: ProposedAction, approval_id: str) -> bool:
        return use_action_approval(store, approval_id, incident_id, action, AT)

    catalog = load_sources(ROOT / "config" / "aws" / "sources.yaml")
    servers = by_tool(tool_servers(simulator, check).values())
    tools = gateway_service_tools(catalog, fake_gateway(catalog, servers))["checkout"]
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
    for function in CREATED.functions:
        client("lambda").delete_function(FunctionName=function)
    logs = client("logs")
    for group in CREATED.log_groups:
        with suppress(logs.exceptions.ResourceNotFoundException):
            logs.delete_log_group(logGroupName=group)
    for parameter in CREATED.parameters:
        client("ssm").delete_parameter(Name=parameter)
    if CREATED.alarms:
        client("cloudwatch").delete_alarms(AlarmNames=CREATED.alarms)
    for role in CREATED.roles:
        iam = client("iam")
        for policy in iam.list_attached_role_policies(RoleName=role)["AttachedPolicies"]:
            iam.detach_role_policy(RoleName=role, PolicyArn=policy["PolicyArn"])
        iam.delete_role(RoleName=role)


AWS_IMPLEMENTATIONS: dict[str, list[Callable[[Path], Any]]] = {
    "event_store": [dynamo_event_store],
    "settings_store": [dynamo_settings_store],
    "launch_quota": [dynamo_launch_quota],
    "dead_letters": [sqs_dead_letters],
    "blob_store": [s3_blob_store],
    "retriever": [s3_vectors_retriever],
    "checkpointer": [dynamo_checkpointer],
    "tool_servers": [dynamo_tool_servers, demo_tool_servers, gateway_tool_servers],
    "scheduler": [eventbridge_scheduler],
    "notifier": [dynamo_inbox_notifier],
    "intake": [
        dynamo_sim_alertmanager_intake,
        dynamo_sim_legacy_monitor_intake,
        cloudwatch_intake,
        legacy_monitor_api_intake,
    ],
    "action_adapter": [
        dynamo_sim_alertmanager_actions,
        dynamo_sim_legacy_monitor_actions,
        cloudwatch_actions,
        legacy_monitor_api_actions,
    ],
}
"""The AWS implementation of each port, by the port's name in `IMPLEMENTATIONS`."""
