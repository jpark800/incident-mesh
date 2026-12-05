"""The incident lifecycle: plain code that opens, groups, pages, escalates and closes incidents.

It runs apart from the investigation, so paging never waits for the AI: it only asks for
investigation jobs (start, resume after an approval, the incident closed) through a hook, after
paging. Each state change is saved with optimistic locking, in one transaction with its events
and the AlertActions it emits.
"""

import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from incimesh.core.approvals import issue_approval
from incimesh.core.models import (
    ACTIVE_STATES,
    SYSTEM,
    Actor,
    AlertAction,
    AlertEvent,
    AlertRef,
    Approval,
    Incident,
    IncidentEvent,
    IncidentState,
    Owner,
    Principal,
    RosterEntry,
    SourceAction,
    new_id,
    utc_now,
)
from incimesh.core.ports import ConflictError, EventStore, Notifier, Scheduler, SettingsStore


class IncidentNotFound(LookupError):
    pass


class InvalidTransition(Exception):
    """The incident's state doesn't allow the requested change."""


def escalation_key(incident_id: str) -> str:
    return f"escalation:{incident_id}"


def watchdog_key(incident_id: str) -> str:
    return f"watchdog:{incident_id}"


WATCHDOG_RESUMES = 2
"""How many times the stuck-run sweeper sends a stalled investigation's job again before it
marks the investigation failed (#144)."""
RUN_EVENTS = frozenset(
    {
        "investigation_started",
        "investigation_resumed",
        "tool_called",
        "tool_call_rejected",
        "diagnosis",
        "proposal_rejected",
        "approved",
        "action_started",
        "action_result",
        "verified",
    }
)
"""The events that show an investigation making progress. Pages and source updates don't."""


def last_progress(incident: Incident, events: Sequence[IncidentEvent]) -> datetime:
    """When the investigation last made progress: its latest run event, or else the opening."""
    return max((e.at for e in events if e.type in RUN_EVENTS), default=incident.opened_at)


def retry[T](change: Callable[[], T], attempts: int = 3) -> T:
    """Run a system-driven change again, re-reading the incident, if a concurrent change won."""
    for _ in range(attempts - 1):
        try:
            return change()
        except ConflictError:
            pass
    return change()


def actor_for(principal: Principal) -> Actor:
    return Actor(type="system" if principal.type == "policy" else principal.type, id=principal.id)


def alert_data(alert: AlertEvent) -> dict[str, Any]:
    return {
        "source": alert.source,
        "source_alert_id": alert.source_alert_id,
        "summary": alert.summary,
    }


@dataclass
class Lifecycle:
    store: EventStore
    settings: SettingsStore
    scheduler: Scheduler
    notifier: Notifier
    owners: Mapping[str, Owner | None] = field(default_factory=dict[str, Owner | None])
    clock: Callable[[], datetime] = utc_now
    grouping_window: timedelta = timedelta(minutes=15)
    auto_close: bool = False
    investigation_jobs: Callable[[Mapping[str, str]], None] | None = None
    """Where requests for investigation jobs go: start, resume after an approval, closed."""
    stuck_after: timedelta = timedelta(minutes=15)
    """How long a running investigation may go without a new event before the stuck-run sweeper
    sends its job again (#144)."""
    _intake: threading.Lock = field(default_factory=threading.Lock, init=False, repr=False)

    def receive(self, alert: AlertEvent) -> Incident | None:
        """Handle an alert from any source. Returns the incident it opened or joined, if any."""
        with self._intake:
            if not self.store.record_alert(alert):
                return None
            if alert.status == "resolved":
                return retry(lambda: self._recovered(alert))
            return retry(lambda: self._firing(alert))

    def acknowledge(self, incident_id: str, actor: Actor) -> Incident:
        incident = self._get(incident_id, ("open",), "acknowledge")
        event = self._event(incident, "acknowledged", actor)
        incident, actions = self._emit(incident, "acknowledge", actor, event.id)
        saved = self.store.update_incident(
            incident.model_copy(update={"state": "acknowledged"}), [event], actions
        )
        self.scheduler.cancel(escalation_key(incident_id))
        self.notifier.incident_changed(saved)
        return saved

    def escalate(self, incident_id: str, actor: Actor) -> Incident:
        return self._escalate(self._get(incident_id, ACTIVE_STATES, "escalate"), actor)

    def on_timer(self, payload: Mapping[str, str]) -> None:
        """An escalation check came due: escalate if nobody has acknowledged the incident."""

        def check() -> None:
            incident = self.store.get_incident(payload["incident_id"])
            if incident is not None and incident.state == "open":
                self._escalate(incident, SYSTEM)

        retry(check)

    def on_watchdog(self, payload: Mapping[str, str]) -> None:
        """The stuck-run sweeper's check of one investigation (#144). A run still making
        progress is checked again later. One with no new run event for `stuck_after`, as when its
        process stopped, or one that never started, as when its job was lost, gets its job again,
        which carries on from the checkpoint; after `WATCHDOG_RESUMES` tries it is marked failed.
        People are paged either way."""
        incident_id = payload["incident_id"]
        resumes = int(payload.get("resumes", "0"))
        incident = self.store.get_incident(incident_id)
        if incident is None:
            return
        never_started = incident.investigation_status is None and incident.state in ACTIVE_STATES
        if incident.investigation_status != "running" and not never_started:
            return
        last = last_progress(incident, self.store.events(incident_id))
        if self.clock() - last < self.stuck_after:
            self._arm_watchdog(incident_id, last + self.stuck_after, resumes)
            return
        quiet = int((self.clock() - last).total_seconds() // 60)
        if resumes < WATCHDOG_RESUMES:
            self.record(incident_id, "investigation_resumed", SYSTEM, {"quiet_minutes": quiet})
            if self.investigation_jobs is not None:
                self.investigation_jobs({"job": "investigate", "incident_id": incident_id})
            self._arm_watchdog(incident_id, self.clock() + self.stuck_after, resumes + 1)
            return
        self.record(
            incident_id,
            "investigation_failed",
            SYSTEM,
            {"error": f"stopped without finishing: nothing new for {quiet} minutes"},
            investigation_status="failed",
        )

    def resolve(self, incident_id: str, actor: Actor) -> Incident:
        """Mark the incident resolved and close it, emitting resolve for every grouped alert."""
        incident = self._get(incident_id, ACTIVE_STATES, "resolve")
        resolved = self._event(incident, "resolved", actor)
        closed = self._event(incident, "closed", actor)
        incident, actions = self._emit(incident, "resolve", actor, closed.id)
        saved = self.store.update_incident(
            incident.model_copy(update={"state": "closed"}), [resolved, closed], actions
        )
        self.scheduler.cancel(escalation_key(incident_id))
        self.notifier.incident_changed(saved)
        self._job("closed", incident_id)
        return saved

    def approve(self, incident_id: str, approver: Principal) -> tuple[Incident, Approval]:
        """Approve the proposed action, acknowledging the incident if nobody has yet."""
        incident = self._get(incident_id, ("open", "acknowledged"), "approve")
        action = incident.proposed_action
        if action is None or incident.investigation_status != "awaiting_decision":
            raise InvalidTransition(f"incident {incident_id} has no action awaiting a decision")
        approval = issue_approval(
            incident_id, action, approver, self.settings.load().roster, self.clock()
        )
        actor = actor_for(approver)
        event = self._event(
            incident,
            "approved",
            actor,
            {"approval_id": approval.id, "action": action.name, "params": action.params},
        )
        updated, actions = incident, list[AlertAction]()
        if incident.state == "open":
            updated, actions = self._emit(incident, "acknowledge", actor, event.id)
        saved = self.store.update_incident(
            updated.model_copy(update={"state": "acknowledged", "investigation_status": "running"}),
            [event],
            actions,
        )
        self.store.add_approval(approval)
        self.scheduler.cancel(escalation_key(incident_id))
        self.notifier.incident_changed(saved)
        self._job("resume", incident_id, approval_id=approval.id)
        return saved, approval

    def record(
        self,
        incident_id: str,
        type: str,
        actor: Actor,
        data: dict[str, Any] | None = None,
        **changes: Any,
    ) -> Incident:
        """Save an event from the investigation, with any changes to the incident.

        An event alone doesn't bump the incident's version, so it never conflicts with people's
        actions. Changes are retried on conflicts, since the investigation is a system change.
        """

        def change() -> Incident:
            incident = self.store.get_incident(incident_id)
            if incident is None:
                raise IncidentNotFound(f"no incident {incident_id}")
            event = self._event(incident, type, actor, data)
            if not changes:
                self.store.append_event(event)
                return incident
            saved = self.store.update_incident(incident.model_copy(update=changes), [event])
            self.notifier.incident_changed(saved)
            return saved

        return retry(change)

    def _firing(self, alert: AlertEvent) -> Incident:
        incident = self.store.find_open_incident(alert.service, self.clock() - self.grouping_window)
        if incident is None:
            return self._open(alert)
        current = self._ref(incident, alert)
        if current is not None and current.status == "firing":
            return incident
        ref = (
            self._new_ref(alert)
            if current is None
            else current.model_copy(update={"status": "firing"})
        )
        others = tuple(r for r in incident.alerts if not r.is_for(ref.source, ref.source_alert_id))
        updated = incident.model_copy(update={"alerts": (*others, ref)})
        event = self._event(incident, "alert_grouped", SYSTEM, alert_data(alert))
        actions: list[AlertAction] = []
        if incident.state != "open":
            updated, actions = self._emit(updated, "acknowledge", SYSTEM, event.id, only=ref)
        saved = self.store.update_incident(updated, [event], actions)
        self.notifier.incident_changed(saved)
        return saved

    def _open(self, alert: AlertEvent) -> Incident:
        incident = Incident(
            id=new_id("inc"),
            service=alert.service,
            alert_type=alert.alert_type,
            title=alert.summary,
            alerts=(self._new_ref(alert),),
            opened_at=self.clock(),
            owner=self.owners.get(alert.service),
        )
        self.store.create_incident(
            incident, [self._event(incident, "opened", SYSTEM, alert_data(alert))]
        )
        roster = self.settings.load().roster
        self.notifier.page(incident, roster[0] if roster else None)
        self._schedule_check(incident)
        self._job("investigate", incident.id)
        return incident

    def _recovered(self, alert: AlertEvent) -> Incident | None:
        incident = self.store.find_incident_for_alert(alert.source, alert.source_alert_id)
        ref = None if incident is None else self._ref(incident, alert)
        if incident is None or ref is None:
            return None
        if incident.state not in ACTIVE_STATES or ref.status == "resolved":
            self.store.append_event(self._event(incident, "alert_echo", SYSTEM, alert_data(alert)))
            return incident
        alerts = tuple(
            r.model_copy(update={"status": "resolved"}) if r == ref else r for r in incident.alerts
        )
        saved = self.store.update_incident(
            incident.model_copy(update={"alerts": alerts}),
            [self._event(incident, "recovery_reported", SYSTEM, alert_data(alert))],
        )
        if self.auto_close and all(r.status == "resolved" for r in saved.alerts):
            return self.resolve(saved.id, SYSTEM)
        self.notifier.incident_changed(saved)
        return saved

    def _escalate(self, incident: Incident, actor: Actor) -> Incident:
        roster = self.settings.load().roster
        level = incident.escalation_level + 1
        saved = self.store.update_incident(
            incident.model_copy(update={"escalation_level": level}),
            [self._event(incident, "escalated", actor, {"level": level})],
        )
        people: Sequence[RosterEntry | None] = (
            [roster[level]] if level < len(roster) else list(roster) or [None]
        )
        for person in people:
            self.notifier.page(saved, person)
        if saved.state == "open":
            self._schedule_check(saved)
        return saved

    def _job(self, job: str, incident_id: str, **details: str) -> None:
        if self.investigation_jobs is not None:
            self.investigation_jobs({"job": job, "incident_id": incident_id, **details})
            if job in ("investigate", "resume"):
                self._arm_watchdog(incident_id, self.clock() + self.stuck_after, 0)

    def _arm_watchdog(self, incident_id: str, at: datetime, resumes: int) -> None:
        self.scheduler.schedule(
            watchdog_key(incident_id),
            at,
            {"watchdog": "investigation", "incident_id": incident_id, "resumes": str(resumes)},
        )

    def _schedule_check(self, incident: Incident) -> None:
        timeout = self.settings.load().escalation_timeout
        self.scheduler.schedule(
            escalation_key(incident.id), self.clock() + timeout, {"incident_id": incident.id}
        )

    def _emit(
        self,
        incident: Incident,
        action: SourceAction,
        actor: Actor,
        cause_event_id: str,
        only: AlertRef | None = None,
    ) -> tuple[Incident, list[AlertAction]]:
        """One AlertAction per grouped alert (or only one), each with the alert's next sequence."""
        alerts: list[AlertRef] = []
        actions: list[AlertAction] = []
        for ref in incident.alerts:
            if only is None or ref.is_for(only.source, only.source_alert_id):
                ref = ref.model_copy(update={"sequence": ref.sequence + 1})
                actions.append(
                    AlertAction(
                        action_id=new_id("act"),
                        sequence=ref.sequence,
                        incident_id=incident.id,
                        source=ref.source,
                        source_alert_id=ref.source_alert_id,
                        action=action,
                        actor=actor,
                        cause_event_id=cause_event_id,
                    )
                )
            alerts.append(ref)
        return incident.model_copy(update={"alerts": tuple(alerts)}), actions

    def _new_ref(self, alert: AlertEvent) -> AlertRef:
        """A new alert in an incident. Its sequence carries on from any earlier incident."""
        previous = self.store.find_incident_for_alert(alert.source, alert.source_alert_id)
        earlier = None if previous is None else self._ref(previous, alert)
        return AlertRef(
            source=alert.source,
            source_alert_id=alert.source_alert_id,
            status="firing",
            sequence=0 if earlier is None else earlier.sequence,
            metric=alert.metric,
            threshold=alert.threshold,
            url=alert.url,
        )

    def _get(self, incident_id: str, allowed: Sequence[IncidentState], change: str) -> Incident:
        incident = self.store.get_incident(incident_id)
        if incident is None:
            raise IncidentNotFound(f"no incident {incident_id}")
        if incident.state not in allowed:
            raise InvalidTransition(
                f"can't {change} incident {incident_id}: it is {incident.state}"
            )
        return incident

    def _event(
        self, incident: Incident, type: str, actor: Actor, data: dict[str, Any] | None = None
    ) -> IncidentEvent:
        return IncidentEvent(
            id=new_id("evt"),
            incident_id=incident.id,
            type=type,
            at=self.clock(),
            actor=actor,
            data=data or {},
        )

    @staticmethod
    def _ref(incident: Incident, alert: AlertEvent) -> AlertRef | None:
        return next(
            (r for r in incident.alerts if r.is_for(alert.source, alert.source_alert_id)), None
        )
