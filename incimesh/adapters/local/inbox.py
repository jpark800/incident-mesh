"""The dashboard inbox: every page is an event in the event log, so it always reaches someone."""

from collections.abc import Callable
from datetime import datetime

from incimesh.core.models import SYSTEM, Incident, IncidentEvent, RosterEntry, new_id, utc_now
from incimesh.core.ports import EventStore


class InboxNotifier:
    def __init__(self, store: EventStore, clock: Callable[[], datetime] = utc_now):
        self.store = store
        self.clock = clock

    def page(self, incident: Incident, person: RosterEntry | None) -> None:
        self.store.append_event(
            IncidentEvent(
                id=new_id("evt"),
                incident_id=incident.id,
                type="page",
                at=self.clock(),
                actor=SYSTEM,
                data={
                    "to": person.name if person else None,
                    "slack_id": person.slack_id if person else None,
                    "level": incident.escalation_level,
                },
            )
        )

    def incident_changed(self, incident: Incident) -> None:
        """The inbox reads incidents from the event log, so there is nothing to update."""
