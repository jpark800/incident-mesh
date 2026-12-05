"""The traffic generator: requests to `checkout`'s `live` alias, one every 10 seconds for a minute.

EventBridge Scheduler runs it each minute while a scenario runs, from a schedule that launching the
scenario sets to end after a while, so it costs nothing between scenarios.
"""

import os
import time
from typing import Any

import boto3

REQUESTS = 6
SPACING_SECONDS = 10.0


def handler(event: dict[str, Any], context: Any) -> dict[str, int]:
    client = boto3.client("lambda")
    start = time.monotonic()
    sent = 0
    for n in range(REQUESTS):
        delay = start + n * SPACING_SECONDS - time.monotonic()
        if delay > 0:
            time.sleep(delay)
        client.invoke(
            FunctionName=os.environ["CHECKOUT_FUNCTION"],
            Qualifier=os.environ["CHECKOUT_ALIAS"],
            InvocationType="Event",
            Payload=b"{}",
        )
        sent += 1
    return {"sent": sent}
