"""The demo environment on AWS (#134): launching a scenario on the demo service, and the platform's
and CloudWatch's tools reading it.

`DemoService` stands where the local `Simulator` does. Launching a scenario:

1. Writes its history to CloudWatch: the fixture metrics, under the launch's own `Run` dimension,
   and the fixture log lines, in a log stream of their own, moved in time as locally (#106).
2. Writes the play the service follows to S3: its faulty and healthy log lines and metric levels.
3. Sets the service up as the scenario leaves it: the flags its last log lines have on, no reserved
   concurrency, and each fixture deploy as a Lambda version, with the `live` alias on the last.
   The deploy log, with the fixture's times and notes, is the platform's record, in the simulator
   table.
4. Starts the traffic generator's schedule, which ends after `traffic_minutes`.

Firing the scenario's alarms is the CloudWatch source's job. The demo-env stack writes the names
of what it made to an SSM parameter; when it is gone, as after `make pause`, nothing launches.
"""

import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from incimesh.adapters.aws.dynamodb import Table, item, text
from incimesh.adapters.local.simulator import iso, read_fixture, scenario_time
from incimesh.core.models import Model, new_id, utc_now
from incimesh.core.scenario import Scenario, load_scenario

if TYPE_CHECKING:
    from types_boto3_cloudwatch.client import CloudWatchClient
    from types_boto3_cloudwatch.type_defs import DimensionTypeDef, MetricDatumTypeDef
    from types_boto3_lambda.client import LambdaClient
    from types_boto3_logs.client import CloudWatchLogsClient
    from types_boto3_logs.type_defs import InputLogEventTypeDef
    from types_boto3_s3.client import S3Client
    from types_boto3_scheduler.client import EventBridgeSchedulerClient
    from types_boto3_ssm.client import SSMClient

PLAYED_LINES = 30
"""Log lines in each state of the play: 5 minutes of the fixture's, at one every 10 seconds."""
TRANSIENT = timedelta(minutes=3)
"""How long a transient fault lasts after the launch."""


class DemoPaused(RuntimeError):
    """The demo environment isn't deployed, so scenarios can't launch."""


class DemoEnvironment(Model):
    """What the demo-env stack made, as it writes it to SSM."""

    service: str
    function: str
    """The demo service's Lambda function, whose `alias` takes the traffic."""
    alias: str
    flags_parameter: str
    log_group: str
    namespace: str
    """The CloudWatch namespace of the service's metrics."""
    play_bucket: str
    play_key: str
    traffic_function_arn: str
    traffic_role_arn: str
    """The role EventBridge Scheduler invokes the traffic generator with."""
    traffic_minutes: int = 30
    legacy_monitor_url: str | None = None
    """The simulated legacy monitor's function URL (#140)."""
    legacy_monitor_key_parameter: str | None = None
    """The SSM SecureString holding the monitor's API key."""


@dataclass(frozen=True)
class DemoClients:
    lambdas: "LambdaClient"
    ssm: "SSMClient"
    cloudwatch: "CloudWatchClient"
    logs: "CloudWatchLogsClient"
    s3: "S3Client"
    scheduler: "EventBridgeSchedulerClient"


def play(
    scenario: Scenario, run: str, at: datetime, environment: DemoEnvironment
) -> dict[str, Any]:
    """What the service does while the scenario runs: in its faulty state, the fixture's last log
    lines and metric levels; in its healthy state, its first. Times are the launch's."""
    metrics: dict[str, list[dict[str, Any]]] = read_fixture(scenario, "metrics")
    lines = fixture_lines(scenario)
    first = min(datetime.fromisoformat(p["at"]) for series in metrics.values() for p in series)
    return {
        "scenario": scenario.id,
        "run": run,
        "service": scenario.service,
        "namespace": environment.namespace,
        "started_at": iso(at),
        "history_minutes": (scenario_time(scenario) - first) // timedelta(minutes=1) + 1,
        "until": iso(at + TRANSIENT) if scenario.fault.type == "transient" else None,
        "fault": scenario.fault.model_dump(),
        "logs": bool(lines),
        "faulty": {
            "lines": lines[-PLAYED_LINES:],
            "metrics": {name: series[-1]["value"] for name, series in metrics.items()},
        },
        "healthy": {
            "lines": lines[:PLAYED_LINES],
            "metrics": {name: series[0]["value"] for name, series in metrics.items()},
        },
    }


def fixture_lines(scenario: Scenario) -> list[dict[str, Any]]:
    if "logs" not in scenario.fixtures:
        return []
    return [json.loads(line) for line in scenario.fixtures["logs"].read_text().splitlines()]


class DemoService:
    """The demo service's backend: launching scenarios on it, and the tools' reads and actions."""

    def __init__(
        self,
        clients: DemoClients,
        sim_table: Table,
        scenarios_dir: Path,
        environment: Callable[[], DemoEnvironment | None],
        schedule_group: str,
        clock: Callable[[], datetime] = utc_now,
    ):
        self.clients = clients
        self.table = sim_table
        self.scenarios_dir = scenarios_dir
        self.environment = environment
        self.schedule_group = schedule_group
        self.clock = clock

    # Launching

    def start(self, scenario: Scenario, at: datetime) -> None:
        environment = self._environment(scenario.service, DemoPaused)
        run = new_id("run")
        played = play(scenario, run, at, environment)
        shift = at - scenario_time(scenario)
        self._write_history(scenario, environment, run, shift)
        self.clients.s3.put_object(
            Bucket=environment.play_bucket,
            Key=environment.play_key,
            Body=json.dumps(played).encode(),
        )
        lines = fixture_lines(scenario)
        on: list[str] = lines[-1].get("flags", []) if lines else []
        flags = dict.fromkeys(on, True)
        if scenario.fault.type == "feature_flag" and scenario.fault.flag:
            flags[scenario.fault.flag] = True
        self._save_flags(environment, flags)
        self.clients.lambdas.delete_function_concurrency(FunctionName=environment.function)
        deploys: list[dict[str, Any]] = (
            read_fixture(scenario, "deploys") if "deploys" in scenario.fixtures else []
        )
        log = [
            deploy | {"deployed_at": iso(datetime.fromisoformat(deploy["deployed_at"]) + shift)}
            for deploy in deploys
        ]
        if log:
            self._move_live(environment, log[-1]["version"])
        self._save_log(scenario.service, log)
        self._start_traffic(environment, at)

    def _write_history(
        self, scenario: Scenario, environment: DemoEnvironment, run: str, shift: timedelta
    ) -> None:
        metrics: dict[str, list[dict[str, Any]]] = read_fixture(scenario, "metrics")
        data: list[MetricDatumTypeDef] = [
            {
                "MetricName": name,
                "Dimensions": [
                    {"Name": "Service", "Value": scenario.service},
                    {"Name": "Run", "Value": run},
                ],
                "Timestamp": datetime.fromisoformat(point["at"]) + shift,
                "Value": float(point["value"]),
            }
            for name, series in metrics.items()
            for point in series
        ]
        for start in range(0, len(data), 1000):
            self.clients.cloudwatch.put_metric_data(
                Namespace=environment.namespace, MetricData=data[start : start + 1000]
            )
        lines = fixture_lines(scenario)
        if not lines:
            return
        stream = f"history/{run}"
        self.clients.logs.create_log_stream(
            logGroupName=environment.log_group, logStreamName=stream
        )
        events: list[InputLogEventTypeDef] = [
            {
                "timestamp": int((datetime.fromisoformat(line["ts"]) + shift).timestamp() * 1000),
                "message": json.dumps(
                    line | {"ts": iso(datetime.fromisoformat(line["ts"]) + shift)}
                ),
            }
            for line in lines
        ]
        self.clients.logs.put_log_events(
            logGroupName=environment.log_group,
            logStreamName=stream,
            logEvents=sorted(events, key=lambda event: event["timestamp"]),
        )

    def _start_traffic(self, environment: DemoEnvironment, at: datetime) -> None:
        schedule: dict[str, Any] = {
            "Name": f"traffic-{environment.service}",
            "GroupName": self.schedule_group,
            "ScheduleExpression": "rate(1 minute)",
            "EndDate": at + timedelta(minutes=environment.traffic_minutes),
            "FlexibleTimeWindow": {"Mode": "OFF"},
            "Target": {
                "Arn": environment.traffic_function_arn,
                "RoleArn": environment.traffic_role_arn,
                "Input": "{}",
            },
        }
        scheduler = self.clients.scheduler
        try:
            scheduler.update_schedule(**schedule)
        except scheduler.exceptions.ResourceNotFoundException:
            scheduler.create_schedule(**schedule)
        self.clients.lambdas.invoke(
            FunctionName=environment.traffic_function_arn, InvocationType="Event", Payload=b"{}"
        )

    # What the tools read

    def scenario(self, service: str) -> Scenario | None:
        played = self._play(service)
        if played is None:
            return None
        return load_scenario(self.scenarios_dir / f"{played['scenario']}.yaml")

    def started_at(self, service: str) -> datetime | None:
        played = self._play(service)
        return None if played is None else datetime.fromisoformat(played["started_at"])

    def metrics(self, service: str, metric: str) -> list[dict[str, Any]]:
        """The metric each minute: the launch's history, then what the service reported since."""
        played = self._played(service)
        known = sorted(played["healthy"]["metrics"])
        if metric not in known:
            raise LookupError(f"no metric {metric}; {service} has {', '.join(known)}")
        started = datetime.fromisoformat(played["started_at"])
        history = started - timedelta(minutes=played["history_minutes"])
        found: dict[datetime, float] = {}
        for query, since, until in (
            ("history", history, started),
            ("live", started, self.clock() + timedelta(minutes=1)),
        ):
            dimensions: list[DimensionTypeDef] = [{"Name": "Service", "Value": service}]
            if query == "history":
                dimensions.append({"Name": "Run", "Value": played["run"]})
            result = self.clients.cloudwatch.get_metric_data(
                MetricDataQueries=[
                    {
                        "Id": query,
                        "MetricStat": {
                            "Metric": {
                                "Namespace": played["namespace"],
                                "MetricName": metric,
                                "Dimensions": dimensions,
                            },
                            "Period": 60,
                            "Stat": "Average",
                        },
                    }
                ],
                StartTime=since,
                EndTime=until,
                ScanBy="TimestampAscending",
            )
            for series in result["MetricDataResults"]:
                found |= dict(
                    zip(series.get("Timestamps", []), series.get("Values", []), strict=True)
                )
        return [
            {"at": iso(at.astimezone(UTC)), "value": round(value, 4)}
            for at, value in sorted(found.items())
        ]

    def logs(self, service: str) -> list[dict[str, Any]]:
        """The service's request lines: the launch's history, then what it logged since."""
        played = self._played(service)
        environment = self._environment(service, LookupError)
        started = datetime.fromisoformat(played["started_at"])
        since = started - timedelta(minutes=played["history_minutes"])
        lines: list[dict[str, Any]] = []
        paginator = self.clients.logs.get_paginator("filter_log_events")
        for page in paginator.paginate(
            logGroupName=environment.log_group,
            startTime=int(since.timestamp() * 1000),
            endTime=int((self.clock() + timedelta(minutes=1)).timestamp() * 1000),
            PaginationConfig={"MaxItems": 5000},
        ):
            for event in page.get("events", []):
                stream = event.get("logStreamName", "")
                if stream.startswith("history/") and stream != f"history/{played['run']}":
                    continue
                if not stream.startswith("history/") and event.get("timestamp", 0) < int(
                    started.timestamp() * 1000
                ):
                    continue
                line = request_line(event.get("message", ""))
                if line is not None:
                    lines.append(line)
        if not lines:
            raise LookupError(f"logs are unavailable for {service}")
        return sorted(lines, key=lambda line: line["ts"])

    def deploys(self, service: str) -> list[dict[str, Any]]:
        self._played(service)
        saved = self.table.get(f"platform#{service}", "deploys")
        return [] if saved is None else json.loads(text(saved, "data"))

    # Actions

    def rollback(self, service: str, to_version: str) -> str:
        environment = self._environment(service, LookupError)
        log = self.deploys(service)
        if to_version not in {deploy["version"] for deploy in log}:
            raise LookupError(f"{service} has no version {to_version}")
        live = self._live(environment)
        self._move_live(environment, to_version)
        rollback = {
            "version": to_version,
            "deployed_at": iso(self.clock()),
            "deployed_by": "incimesh",
            "note": f"Rollback from {live}",
        }
        self._save_log(service, [*log, rollback])
        return f"{service} now runs {to_version}"

    def toggle_flag(self, service: str, flag: str, enabled: bool) -> str:
        environment = self._environment(service, LookupError)
        parameter = self.clients.ssm.get_parameter(Name=environment.flags_parameter)["Parameter"]
        flags: dict[str, bool] = json.loads(parameter.get("Value", "{}"))
        self._save_flags(environment, flags | {flag: enabled})
        return f"{flag} is now {'on' if enabled else 'off'} for {service}"

    def set_concurrency(self, service: str, limit: int) -> str:
        environment = self._environment(service, LookupError)
        self.clients.lambdas.put_function_concurrency(
            FunctionName=environment.function, ReservedConcurrentExecutions=limit
        )
        return f"{service} concurrency is now limited to {limit}"

    def live_version(self, service: str) -> str | None:
        """The version the `live` alias points at, by its label."""
        return self._live(self._environment(service, LookupError))

    # The service's state

    def _environment[E: Exception](self, service: str, error: type[E]) -> DemoEnvironment:
        environment = self.environment()
        if environment is None:
            raise error("the demo environment is paused: make up STACK=demo-env starts it")
        if environment.service != service:
            raise error(f"the demo environment runs {environment.service}, not {service}")
        return environment

    def _play(self, service: str) -> dict[str, Any] | None:
        environment = self.environment()
        if environment is None or environment.service != service:
            return None
        s3 = self.clients.s3
        try:
            body = s3.get_object(Bucket=environment.play_bucket, Key=environment.play_key)["Body"]
        except s3.exceptions.NoSuchKey:
            return None
        return json.loads(body.read())

    def _played(self, service: str) -> dict[str, Any]:
        played = self._play(service)
        if played is None:
            raise LookupError(f"no data for service {service}")
        return played

    def _save_flags(self, environment: DemoEnvironment, flags: dict[str, bool]) -> None:
        self.clients.ssm.put_parameter(
            Name=environment.flags_parameter, Value=json.dumps(flags), Overwrite=True
        )

    def _save_log(self, service: str, log: list[dict[str, Any]]) -> None:
        self.table.client.put_item(
            TableName=self.table.name,
            Item=item(f"platform#{service}", "deploys", data={"S": json.dumps(log)}),
        )

    def _versions(self, environment: DemoEnvironment) -> tuple[str, dict[str, str]]:
        """The code's hash, and the versions published from that code, by label. A version's
        description is its label and the start of its code's hash."""
        code = self.clients.lambdas.get_function_configuration(FunctionName=environment.function)[
            "CodeSha256"
        ][:16]
        versions: dict[str, str] = {}
        paginator = self.clients.lambdas.get_paginator("list_versions_by_function")
        for page in paginator.paginate(FunctionName=environment.function):
            for version in page.get("Versions", []):
                label, _, sha = version.get("Description", "").partition(" ")
                number = version.get("Version", "$LATEST")
                if number != "$LATEST" and sha == code:
                    versions[label] = number
        return code, versions

    def _move_live(self, environment: DemoEnvironment, label: str) -> None:
        """Point `live` at the version with this label, publishing it first if it is new."""
        lambdas = self.clients.lambdas
        code, versions = self._versions(environment)
        if label not in versions:
            configuration = lambdas.get_function_configuration(FunctionName=environment.function)
            variables = configuration.get("Environment", {}).get("Variables", {})
            lambdas.update_function_configuration(
                FunctionName=environment.function,
                Environment={"Variables": variables | {"VERSION": label}},
            )
            lambdas.get_waiter("function_updated_v2").wait(FunctionName=environment.function)
            versions[label] = lambdas.publish_version(
                FunctionName=environment.function, Description=f"{label} {code}"
            )["Version"]
        lambdas.update_alias(
            FunctionName=environment.function,
            Name=environment.alias,
            FunctionVersion=versions[label],
        )

    def _live(self, environment: DemoEnvironment) -> str | None:
        lambdas = self.clients.lambdas
        version = lambdas.get_alias(FunctionName=environment.function, Name=environment.alias)[
            "FunctionVersion"
        ]
        if version == "$LATEST":
            return None
        configuration = lambdas.get_function_configuration(
            FunctionName=environment.function, Qualifier=version
        )
        return configuration.get("Description", "").partition(" ")[0] or None


def request_line(message: str) -> dict[str, Any] | None:
    """A request line the service logged, leaving out Lambda's own lines and the metric records."""
    if not message.lstrip().startswith("{"):
        return None
    try:
        line = json.loads(message)
    except json.JSONDecodeError:
        return None
    if not isinstance(line, dict) or "_aws" in line or "ts" not in line:
        return None
    return cast(dict[str, Any], line)
