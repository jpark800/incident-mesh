"""The self-hosted Langfuse check (#155): `make check-langfuse`, after `make langfuse-up`.

It runs two scenarios with the scripted model, tracing on, as an experiment on the
`incimesh-check` dataset, the way `evals/compare.py` runs the suite. Then it reads back from the
local Langfuse, through its API: each investigation with its incident ID, the scores on its
trace, and the experiment run on the dataset. It calls no model and writes nothing to
data/evals/. The address must be on this machine; the check refuses any other.
"""

import sys
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
from langfuse import get_client

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "evals"))

import compare  # noqa: E402  (the evals import each other as top-level modules)

from incimesh.app.config import Config  # noqa: E402
from incimesh.app.langfuse_address import require_local_langfuse  # noqa: E402

DATASET = "incimesh-check"
SCENARIOS = ["bad-deploy-checkout", "self-approval-checkout"]
SCORES = {"diagnosed", "root_cause_correct", "action_correct", "tool_calls"}
WAIT_SECONDS = 120
"""Langfuse's worker writes what the SDK sends a few seconds later."""


def wait_for[T](what: str, read: Callable[[], T | None]) -> T:
    deadline = time.monotonic() + WAIT_SECONDS
    while (found := read()) is None:
        if time.monotonic() > deadline:
            sys.exit(f"Not in Langfuse after {WAIT_SECONDS} s: {what}")
        time.sleep(3)
    return found


def main() -> None:
    address = require_local_langfuse()
    health = httpx.get(f"{address}/api/public/health", timeout=10).json()
    print(f"Langfuse {health['version']} at {address}: {health['status']}")
    langfuse = get_client()
    if not langfuse.auth_check():
        sys.exit("The LANGFUSE_* keys in .env don't open the project. Run `make langfuse-up`.")

    start = datetime.now(UTC) - timedelta(seconds=5)
    rows = compare.run_suite(
        Config(tracing="langfuse"), 1, SCENARIOS, None, 2, langfuse, True, DATASET
    )
    langfuse.flush()
    print(f"Ran {len(rows)} scenarios with the scripted model: {rows[0]['langfuse']}")

    def investigations() -> list[Any] | None:
        found = langfuse.api.observations.get_many(
            name="investigation", from_start_time=start, fields="core,basic,metadata"
        ).data
        return found if len(found) >= len(SCENARIOS) else None

    traced = wait_for(f"{len(SCENARIOS)} investigations", investigations)
    for observation in traced:
        incident = (observation.metadata or {}).get("incident_id")
        if not incident:
            sys.exit(f"Investigation {observation.id} has no incident ID")

        def scores(trace: str = observation.trace_id) -> set[str] | None:
            names = {s.name for s in langfuse.api.scores.get_many(trace_id=trace).data}
            return names if names >= SCORES else None

        names = wait_for(f"the scores on trace {observation.trace_id}", scores)
        url = langfuse.get_trace_url(trace_id=observation.trace_id)
        print(f"Incident {incident}: traced, {len(names)} scores, {url}")

    dataset = langfuse.api.datasets.get(DATASET)

    def experiment() -> Any | None:
        runs = langfuse.api.experiments.list(from_start_time=start, dataset_id=dataset.id).data
        return next((r for r in runs if r.item_count == len(SCENARIOS)), None)

    run = wait_for(f"the experiment run on {DATASET}", experiment)
    print(f"Experiment run {run.name!r} on {DATASET}: {run.item_count} items")
    print("The self-hosted Langfuse holds the traces, the scores and the experiment run.")


if __name__ == "__main__":
    main()
