"""The demo service, `checkout`, on Lambda: what the demo breaks and fixes (#134).

It doesn't serve customers. The traffic generator invokes its `live` alias every 10 seconds while a
scenario runs, and each request plays the scenario: it logs one of the scenario's request lines and
reports the scenario's metrics, through CloudWatch's embedded metric format, for the state the
service is in. Launching a scenario writes the play to S3: its faulty and healthy lines and metric
levels, read from the scenario's fixtures.

Which state applies is read from AWS, so the fixes are real:

| Fault | Faulty while |
| :--- | :--- |
| `bad_deploy` | The version serving the request is the bad one; a rollback moves `live` |
| `feature_flag` | The flag is on in SSM Parameter Store |
| `traffic_surge` | The function has no reserved concurrency |
| `transient` | The play's `until` time hasn't passed |
| any other | Always: no action fixes it |

Each request also takes as long as its line says, up to `MAX_LATENCY_MS`.
"""

import json
import os
import time
from datetime import UTC, datetime
from typing import Any

import boto3

MAX_LATENCY_MS = 3000
CACHE_SECONDS = 5.0

cache: dict[str, tuple[float, Any]] = {}


def cached(name: str, load: Any) -> Any:
    """`load()`'s result, read again once it is `CACHE_SECONDS` old."""
    now = time.monotonic()
    if name not in cache or now - cache[name][0] > CACHE_SECONDS:
        cache[name] = (now, load())
    return cache[name][1]


def play() -> dict[str, Any] | None:
    def load() -> dict[str, Any] | None:
        s3 = boto3.client("s3")
        try:
            body = s3.get_object(Bucket=os.environ["PLAY_BUCKET"], Key=os.environ["PLAY_KEY"])
        except s3.exceptions.NoSuchKey:
            return None
        return json.loads(body["Body"].read())

    return cached("play", load)


def flags() -> dict[str, bool]:
    def load() -> dict[str, bool]:
        parameter = boto3.client("ssm").get_parameter(Name=os.environ["FLAGS_PARAMETER"])
        return json.loads(parameter["Parameter"]["Value"])

    return cached("flags", load)


def reserved_concurrency(function_name: str) -> int | None:
    def load() -> int | None:
        found = boto3.client("lambda").get_function_concurrency(FunctionName=function_name)
        return found.get("ReservedConcurrentExecutions")

    return cached("concurrency", load)


def faulty(fault: dict[str, Any], until: str | None, function_name: str) -> bool:
    match fault["type"]:
        case "bad_deploy":
            return os.environ["VERSION"] == fault["version"]
        case "feature_flag":
            return flags().get(fault["flag"], False) is True
        case "traffic_surge":
            return reserved_concurrency(function_name) is None
        case "transient":
            return until is not None and datetime.now(UTC) < datetime.fromisoformat(until)
        case _:
            return True


def emf(
    service: str,
    namespace: str,
    metrics: dict[str, float],
    at: datetime,
    environment: str | None = None,
) -> dict[str, Any]:
    """One embedded-metric-format record: each metric at high resolution, by service. Given the
    demo environment's ID, each is also reported by service and environment, the series the
    alarms watch, so a new environment's alarms start with no data (#150)."""
    dimensions = [["Service"], ["Service", "Environment"]] if environment else [["Service"]]
    return {
        "_aws": {
            "Timestamp": int(at.timestamp() * 1000),
            "CloudWatchMetrics": [
                {
                    "Namespace": namespace,
                    "Dimensions": dimensions,
                    "Metrics": [{"Name": name, "StorageResolution": 1} for name in metrics],
                }
            ],
        },
        "Service": service,
        **({"Environment": environment} if environment else {}),
        **metrics,
    }


def handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    current = play()
    if current is None:
        return {"status": 200, "played": None}
    state = (
        "faulty"
        if faulty(current["fault"], current.get("until"), context.function_name)
        else "healthy"
    )
    lines: list[dict[str, Any]] = current[state]["lines"]
    now = datetime.now(UTC)
    line: dict[str, Any] = (
        dict(lines[int(now.timestamp() // 10) % len(lines)]) if lines else {"status": 200}
    )
    time.sleep(min(int(line.get("latency_ms", 0)), MAX_LATENCY_MS) / 1000)
    line |= {
        "ts": now.isoformat().replace("+00:00", "Z"),
        "request_id": context.aws_request_id,
        "version": os.environ["VERSION"],
    }
    if "flags" in line:
        line["flags"] = sorted(name for name, on in flags().items() if on)
    if current["logs"] and lines:
        print(json.dumps(line))
    metrics = current[state]["metrics"]
    environment = os.environ.get("ENVIRONMENT_ID")
    print(json.dumps(emf(current["service"], current["namespace"], metrics, now, environment)))
    return {"status": line.get("status", 200), "played": state}
