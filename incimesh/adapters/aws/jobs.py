"""Jobs on AWS: one SQS FIFO queue, which the jobs Lambda reads, and EventBridge Scheduler for the
jobs that wait, such as escalation checks.

Each job carries a message group, so jobs for one incident's investigation run one at a time and
in order, while timers never wait behind an investigation. A schedule is named after its key,
which makes replacing and cancelling it a call by name.
"""

import contextlib
import hashlib
import json
import re
import uuid
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from types_boto3_scheduler.client import EventBridgeSchedulerClient
    from types_boto3_scheduler.type_defs import (
        CreateScheduleInputTypeDef,
        RetryPolicyTypeDef,
        TargetTypeDef,
    )
    from types_boto3_sqs.client import SQSClient


def schedule_name(key: str) -> str:
    """A schedule name for the key: its allowed characters, with a hash so names stay unique."""
    readable = re.sub(r"[^0-9A-Za-z_.-]", "-", key)[:55]
    return f"{readable}-{hashlib.sha256(key.encode()).hexdigest()[:8]}"


DUE = "_due"
"""Added to a schedule's message, so two schedules with the same job, due at different times, are
not taken for duplicates by the jobs queue's content-based deduplication (#141)."""


def job_from(body: str) -> dict[str, str]:
    """The job a jobs-queue message carries, from `JobQueue` or a schedule."""
    found: dict[str, str] = json.loads(body)
    found.pop(DUE, None)
    return found


def at_expression(run_at: datetime) -> str:
    return f"at({run_at.astimezone(UTC):%Y-%m-%dT%H:%M:%S})"


class JobQueue:
    def __init__(self, client: "SQSClient", url: str):
        self.client = client
        self.url = url

    def send(self, job: Mapping[str, str], group: str) -> None:
        self.client.send_message(
            QueueUrl=self.url,
            MessageBody=json.dumps(dict(job)),
            MessageGroupId=group,
            MessageDeduplicationId=uuid.uuid4().hex,
        )


SCHEDULE_RETRIES: "RetryPolicyTypeDef" = {
    "MaximumRetryAttempts": 20,
    "MaximumEventAgeInSeconds": 3600,
}
"""How long Scheduler keeps trying to send a due job before it gives the job to the dead-letter
queue (#145)."""


class SqsDeadLetters:
    """The dead-letter queues' depths. SQS counts are approximate and can lag by a minute."""

    def __init__(self, client: "SQSClient", urls: Sequence[str]):
        self.client = client
        self.urls = tuple(urls)

    def depths(self) -> dict[str, int]:
        depths: dict[str, int] = {}
        for url in self.urls:
            attributes = self.client.get_queue_attributes(
                QueueUrl=url, AttributeNames=["ApproximateNumberOfMessages"]
            )["Attributes"]
            depths[url.rsplit("/", 1)[-1]] = int(attributes["ApproximateNumberOfMessages"])
        return depths


class EventBridgeScheduler:
    """One-time schedules in one group, each sending its job to the jobs queue when due, then
    deleting itself. EventBridge Scheduler can't give a FIFO queue a deduplication ID, so the
    jobs queue deduplicates by content (#141). A job Scheduler can't send goes to the dead-letter
    queue, which must be a standard queue (checked 2026-12-04)."""

    def __init__(
        self,
        client: "EventBridgeSchedulerClient",
        group: str,
        queue_arn: str,
        role_arn: str,
        dead_letter_arn: str | None = None,
    ):
        self.client = client
        self.group = group
        self.queue_arn = queue_arn
        self.role_arn = role_arn
        self.dead_letter_arn = dead_letter_arn

    def schedule(self, key: str, run_at: datetime, payload: Mapping[str, str]) -> None:
        name = schedule_name(key)
        target: TargetTypeDef = {
            "Arn": self.queue_arn,
            "RoleArn": self.role_arn,
            "Input": json.dumps(dict(payload) | {DUE: run_at.astimezone(UTC).isoformat()}),
            "SqsParameters": {"MessageGroupId": f"timer-{name}"},
        }
        if self.dead_letter_arn is not None:
            target["RetryPolicy"] = SCHEDULE_RETRIES
            target["DeadLetterConfig"] = {"Arn": self.dead_letter_arn}
        request: CreateScheduleInputTypeDef = {
            "Name": name,
            "GroupName": self.group,
            "ScheduleExpression": at_expression(run_at),
            "ScheduleExpressionTimezone": "UTC",
            "FlexibleTimeWindow": {"Mode": "OFF"},
            "ActionAfterCompletion": "DELETE",
            "Target": target,
        }
        try:
            self.client.create_schedule(**request)
        except self.client.exceptions.ConflictException:
            self.client.update_schedule(**request)

    def cancel(self, key: str) -> None:
        with contextlib.suppress(self.client.exceptions.ResourceNotFoundException):
            self.client.delete_schedule(Name=schedule_name(key), GroupName=self.group)
