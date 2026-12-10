"""The health page's report (#146): one check each for the demo environment, intake, every source,
the agent, Slack and the dead-letter queues.

It reads the event logs of the most recent incidents, as the dashboard does, and calls no source.
So it shows what the system last did, not whether a source would answer now.
"""

import logging
from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta
from typing import Literal

from incimesh.app.composition import Runtime
from incimesh.core.lifecycle import last_progress
from incimesh.core.models import Incident, IncidentEvent, Model
from incimesh.core.ports import DeadLetters

log = logging.getLogger(__name__)

RECENT = 20
"""How many of the most recent incidents the report reads."""
SLACK_WINDOW = timedelta(days=1)
"""How far back the Slack check looks for incidents without a message."""
SLACK_GRACE = timedelta(minutes=1)
"""How long a new incident may go without its Slack message before it counts as missing one."""
ALERT_EVENTS = frozenset({"opened", "alert_grouped", "recovery_reported", "alert_echo"})
FINISHED = frozenset({"awaiting_decision", "done", "failed"})

Status = Literal["ok", "attention", "idle"]
Logs = Mapping[str, Sequence[IncidentEvent]]


class Check(Model):
    kind: Literal["demo", "intake", "source", "agent", "slack", "dead_letters"]
    name: str
    status: Status
    """`attention` when something failed; `idle` when there is nothing to judge by."""
    detail: str
    last_at: datetime | None = None
    """When it last did something, if that is known."""
    incidents: tuple[str, ...] = ()
    """The incidents the detail is about."""


class HealthReport(Model):
    checked_at: datetime
    checks: tuple[Check, ...]
    commit: str | None = None
    """The deployed commit; None for a local run (#157)."""
    release: str | None = None
    """The release tag on the deployed commit, once it has one (#158)."""


def health_report(runtime: Runtime) -> HealthReport:
    incidents = runtime.store.list_incidents(limit=RECENT)
    logs = {incident.id: runtime.store.events(incident.id) for incident in incidents}
    now = runtime.clock()
    checks = (
        demo(runtime.paused()),
        intake(logs),
        *(source(config.id, logs) for config in runtime.sources),
        agent(incidents, logs, now, runtime.lifecycle.stuck_after),
        slack(runtime.slack is not None, incidents, logs, now),
        dead_letters(runtime.dead_letters),
    )
    return HealthReport(
        checked_at=now, checks=checks, commit=runtime.config.commit, release=runtime.config.release
    )


def demo(paused: bool) -> Check:
    if paused:
        return Check(
            kind="demo",
            name="Demo environment",
            status="idle",
            detail="Paused to save cost: scenarios can't launch until it is back up.",
        )
    return Check(kind="demo", name="Demo environment", status="ok", detail="Scenarios can launch.")


def intake(logs: Logs) -> Check:
    alerts = [e for events in logs.values() for e in events if e.type in ALERT_EVENTS]
    if not alerts:
        return Check(
            kind="intake",
            name="Intake",
            status="idle",
            detail=f"No alerts in the last {RECENT} incidents.",
        )
    last = max(alerts, key=lambda e: e.at)
    return Check(
        kind="intake",
        name="Intake",
        status="ok",
        detail=f"{count(len(alerts), 'alert')} in the last {count(len(logs), 'incident')}. "
        f"The latest came from {last.data.get('source')}.",
        last_at=last.at,
        incidents=(last.incident_id,),
    )


def source(source_id: str, logs: Logs) -> Check:
    """A source is ok while its latest status update didn't fail."""
    mine = [e for events in logs.values() for e in events if e.data.get("source") == source_id]
    alerts = [e for e in mine if e.type in ALERT_EVENTS]
    results = [e for e in mine if e.type == "alert_action_result"]
    if not alerts and not results:
        return Check(
            kind="source",
            name=source_id,
            status="idle",
            detail=f"No alerts from it in the last {RECENT} incidents.",
        )
    last = max([*alerts, *results], key=lambda e: e.at)
    result = max(results, key=lambda e: e.at, default=None)
    if result is None:
        return Check(
            kind="source",
            name=source_id,
            status="ok",
            detail=f"{count(len(alerts), 'alert')} from it. No status updates sent yet.",
            last_at=last.at,
        )
    update = f"{result.data.get('action')}: {str(result.data.get('status')).replace('_', ' ')}"
    if result.data.get("status") == "failed":
        return Check(
            kind="source",
            name=source_id,
            status="attention",
            detail=f"Its latest status update failed ({update}). {result.data.get('detail')}",
            last_at=last.at,
            incidents=(result.incident_id,),
        )
    return Check(
        kind="source",
        name=source_id,
        status="ok",
        detail=f"{count(len(alerts), 'alert')} from it. Latest status update: {update}.",
        last_at=last.at,
        incidents=(result.incident_id,),
    )


def agent(
    incidents: Sequence[Incident], logs: Logs, now: datetime, stuck_after: timedelta
) -> Check:
    """Stuck runs first, then the latest finished investigation, newest incident first."""
    running = [i for i in incidents if i.investigation_status == "running"]
    stuck = [i.id for i in running if now - last_progress(i, logs[i.id]) >= stuck_after]
    if stuck:
        minutes = int(stuck_after.total_seconds() // 60)
        return Check(
            kind="agent",
            name="Agent",
            status="attention",
            detail=f"{count(len(stuck), 'investigation')} with no new step for {minutes} minutes "
            "or more. The sweeper sends each one again, then marks it failed.",
            incidents=tuple(stuck),
        )
    finished = next((i for i in incidents if i.investigation_status in FINISHED), None)
    seen = [*running, *([] if finished is None else [finished])]
    last_at = max((last_progress(i, logs[i.id]) for i in seen), default=None)
    if finished is not None and finished.investigation_status == "failed":
        failure = next(
            (e for e in reversed(logs[finished.id]) if e.type == "investigation_failed"), None
        )
        error = "" if failure is None else f" {failure.data.get('error')}"
        return Check(
            kind="agent",
            name="Agent",
            status="attention",
            detail=f"The latest investigation failed.{error}",
            last_at=last_at,
            incidents=(finished.id,),
        )
    if running:
        return Check(
            kind="agent",
            name="Agent",
            status="ok",
            detail=f"{count(len(running), 'investigation')} running.",
            last_at=last_at,
            incidents=tuple(i.id for i in running),
        )
    if finished is not None:
        return Check(
            kind="agent",
            name="Agent",
            status="ok",
            detail="The latest investigation finished.",
            last_at=last_at,
            incidents=(finished.id,),
        )
    return Check(
        kind="agent",
        name="Agent",
        status="idle",
        detail=f"No investigations in the last {RECENT} incidents.",
    )


def slack(configured: bool, incidents: Sequence[Incident], logs: Logs, now: datetime) -> Check:
    """Posting failures are only logged, so an incident without a `slack_message` event, past a
    short grace, shows one."""
    if not configured:
        return Check(kind="slack", name="Slack", status="idle", detail="Not set up here.")
    recent = [i for i in incidents if SLACK_GRACE <= now - i.opened_at < SLACK_WINDOW]
    posted = [e for events in logs.values() for e in events if e.type == "slack_message"]
    last_at = max((e.at for e in posted), default=None)
    missing = [i.id for i in recent if not any(e.type == "slack_message" for e in logs[i.id])]
    if missing:
        return Check(
            kind="slack",
            name="Slack",
            status="attention",
            detail=f"{count(len(missing), 'incident')} from the last day without a Slack "
            "message: posting failed. The server log says why.",
            last_at=last_at,
            incidents=tuple(missing),
        )
    detail = "Every incident from the last day was posted." if recent else "No incidents today."
    return Check(kind="slack", name="Slack", status="ok", detail=detail, last_at=last_at)


def dead_letters(queues: DeadLetters | None) -> Check:
    name = "Dead-letter queues"
    if queues is None:
        return Check(
            kind="dead_letters",
            name=name,
            status="idle",
            detail="None here: a job that fails is logged.",
        )
    try:
        depths = queues.depths()
    except Exception as error:  # the page still shows the other checks
        log.exception("reading the dead-letter queues failed")
        return Check(
            kind="dead_letters",
            name=name,
            status="attention",
            detail=f"Couldn't read them: {error!r}",
        )
    full = [f"{queue} holds {count(n, 'message')}" for queue, n in depths.items() if n]
    if full:
        return Check(
            kind="dead_letters",
            name=name,
            status="attention",
            detail=f"{'; '.join(full)}. Each is a job, alarm notification or action that failed "
            "on every try.",
        )
    return Check(
        kind="dead_letters",
        name=name,
        status="ok",
        detail=f"All {len(depths)} are empty.",
    )


def count(n: int, noun: str) -> str:
    return f"{n} {noun}" if n == 1 else f"{n} {noun}s"
