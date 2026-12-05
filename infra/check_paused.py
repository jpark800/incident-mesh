"""After `make pause`: check that nothing of the project's bills by the hour (#143).

What stays up is billed per request, per GB stored or per monthly active user, so it costs
nothing while nobody uses it. This looks for what would bill while idle:

- resources of a kind that bills by the hour, among those tagged `project = incimesh`;
- CloudWatch alarms, which bill per alarm per month, prorated by the hour;
- recurring EventBridge Scheduler schedules that can still run, such as the traffic generator's;
- provisioned concurrency on the project's Lambda functions.

It exits 1 if it finds any. Reads only; run it with `make check-paused`.
"""

import sys
from collections import Counter
from datetime import UTC, datetime

import boto3

PROJECT = "incimesh"
# Kinds that bill for every hour they exist, by `service:resource type` in the ARN.
HOURLY = {
    "ec2:instance",
    "ec2:natgateway",
    "ec2:elastic-ip",
    "ec2:vpc-endpoint",
    "elasticloadbalancing:loadbalancer",
    "rds:db",
    "rds:cluster",
    "elasticache:cluster",
    "elasticache:serverlesscache",
    "kinesis:stream",
    "es:domain",
    "sagemaker:endpoint",
    "kafka:cluster",
    "ecs:service",
    "eks:cluster",
    "redshift:cluster",
    "memorydb:cluster",
}


def kind(arn: str) -> str:
    parts = arn.split(":")
    return f"{parts[2]}:{parts[5].split('/')[0]}"


def main() -> None:
    found: list[str] = []
    left: Counter[str] = Counter()

    tags = boto3.client("resourcegroupstaggingapi")
    pages = tags.get_paginator("get_resources").paginate(
        TagFilters=[{"Key": "project", "Values": [PROJECT]}]
    )
    functions: list[str] = []
    for page in pages:
        for resource in page["ResourceTagMappingList"]:
            arn = resource["ResourceARN"]
            stack = next((t["Value"] for t in resource["Tags"] if t["Key"] == "stack"), "?")
            left[stack] += 1
            if kind(arn) in HOURLY:
                found.append(f"{kind(arn)} {arn.split(':')[-1]} ({stack})")
            if kind(arn) == "lambda:function":
                functions.append(arn.split(":")[-1])

    alarms = boto3.client("cloudwatch").describe_alarms(AlarmNamePrefix=PROJECT)
    found += [f"CloudWatch alarm {a['AlarmName']}" for a in alarms["MetricAlarms"]]
    found += [f"CloudWatch alarm {a['AlarmName']}" for a in alarms["CompositeAlarms"]]

    scheduler = boto3.client("scheduler")
    for group in scheduler.list_schedule_groups(NamePrefix=PROJECT)["ScheduleGroups"]:
        schedules = scheduler.get_paginator("list_schedules").paginate(GroupName=group["Name"])
        for page in schedules:
            for summary in page["Schedules"]:
                schedule = scheduler.get_schedule(Name=summary["Name"], GroupName=group["Name"])
                ends = schedule.get("EndDate")
                if not schedule["ScheduleExpression"].startswith("at(") and (
                    ends is None or ends > datetime.now(UTC)
                ):
                    found.append(f"recurring schedule {group['Name']}/{summary['Name']}")

    lambdas = boto3.client("lambda")
    for function in functions:
        configs = lambdas.list_provisioned_concurrency_configs(FunctionName=function)
        if configs["ProvisionedConcurrencyConfigs"]:
            found.append(f"provisioned concurrency on {function}")

    print(
        "Still up, billed only when used or for what they store: "
        + ", ".join(f"{count} in {stack}" for stack, count in sorted(left.items()))
    )
    if found:
        print("Billed by the hour:")
        for line in found:
            print(f"  {line}")
        sys.exit(1)
    print("Nothing of the project's bills by the hour.")


if __name__ == "__main__":
    main()
