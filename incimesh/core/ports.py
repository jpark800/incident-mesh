"""Interfaces the core and the app depend on.

Adapters implement them, and tests/contract checks every implementation.

The chat model and the workflow checkpointer are not here: LangChain's and LangGraph's interfaces
serve as those ports.
"""

from collections.abc import Mapping, Sequence
from datetime import date, datetime
from typing import Any, Literal, Protocol

from incimesh.core.models import (
    AlertAction,
    AlertActionResult,
    AlertEvent,
    AlertType,
    Approval,
    Incident,
    IncidentEvent,
    MemoryDocument,
    RosterEntry,
    Settings,
    SourceAction,
)


class ConflictError(Exception):
    """The incident changed after it was read, so the update was not saved."""


class EventStore(Protocol):
    """The event log, incidents, approvals and the AlertAction outbox."""

    def create_incident(self, incident: Incident, events: Sequence[IncidentEvent]) -> None: ...

    def get_incident(self, incident_id: str) -> Incident | None: ...

    def list_incidents(self, limit: int = 50) -> list[Incident]:
        """The most recently opened incidents first."""
        ...

    def find_open_incident(self, service: str, since: datetime) -> Incident | None:
        """The newest incident for the service opened at or after `since` and not yet resolved."""
        ...

    def find_incident_for_alert(self, source: str, source_alert_id: str) -> Incident | None:
        """The most recently opened incident that groups this source alert."""
        ...

    def record_alert(self, alert: AlertEvent) -> bool:
        """Remember the alert. False if the same source, alert, status and time were seen before."""
        ...

    def update_incident(
        self,
        incident: Incident,
        events: Sequence[IncidentEvent] = (),
        actions: Sequence[AlertAction] = (),
    ) -> Incident:
        """Save the incident with its events and outbox actions in one transaction.

        Succeeds only if the stored version equals `incident.version`, and returns the incident
        with the version incremented. Otherwise raises ConflictError and saves nothing.
        """
        ...

    def append_event(self, event: IncidentEvent) -> None: ...

    def events(self, incident_id: str) -> list[IncidentEvent]:
        """The incident's events in the order they were written."""
        ...

    def pending_actions(self) -> list[AlertAction]:
        """Outbox actions not yet marked delivered, oldest first."""
        ...

    def mark_delivered(self, action_id: str) -> None: ...

    def add_approval(self, approval: Approval) -> None: ...

    def use_approval(self, approval_id: str, used_at: datetime) -> Approval | None:
        """Mark the approval used and return it, or None if it is unknown or already used."""
        ...


class SettingsStore(Protocol):
    def load(self) -> Settings:
        """The saved settings, or the defaults if none were saved."""
        ...

    def save(self, settings: Settings) -> None: ...


LaunchLimit = Literal["person", "total"]


class DeadLetters(Protocol):
    """Where jobs, alarm notifications and actions go after their last try (#145)."""

    def depths(self) -> dict[str, int]:
        """How many messages each dead-letter queue holds, by queue name."""
        ...


class LaunchQuota(Protocol):
    """Scenario launches counted per person and day, for the daily limits (#143)."""

    def take(
        self, person: str, day: date, per_person: int | None, total: int | None
    ) -> LaunchLimit | None:
        """Count one launch by the person on the day, or, if it would pass a limit, count nothing
        and return which one. None for a limit means no limit. Concurrent calls never pass a
        limit between them."""
        ...


class BlobStore(Protocol):
    """Large tool outputs, kept out of graph state."""

    def put(self, data: bytes) -> str:
        """Store the data and return a reference to it."""
        ...

    def get(self, ref: str) -> bytes:
        """Raises KeyError for an unknown reference."""
        ...


class Retriever(Protocol):
    def add(self, document: MemoryDocument) -> None:
        """Add or replace the document, such as a written-back resolution or a scenario fixture.
        `replace_seed` never removes it."""
        ...

    def replace_seed(self, documents: Sequence[MemoryDocument]) -> list[str]:
        """Make the seed memory exactly these documents: add or replace each, then remove the
        seed documents not among them. Returns the IDs removed (#195)."""
        ...

    def search(
        self,
        collection: Literal["runbooks", "incidents"],
        query: str,
        service: str,
        alert_type: AlertType | None = None,
        limit: int = 5,
    ) -> list[MemoryDocument]:
        """Best matches first, from documents for the service or for every service ("*"),
        leaving out those the implementation judges unrelated to the query (#105)."""
        ...


class Scheduler(Protocol):
    def schedule(self, key: str, run_at: datetime, payload: Mapping[str, str]) -> None:
        """Run the job at `run_at`, replacing any job with the same key."""
        ...

    def cancel(self, key: str) -> None:
        """Cancel the job if it hasn't run. Unknown keys are ignored."""
        ...


class Notifier(Protocol):
    def page(self, incident: Incident, person: RosterEntry | None) -> None:
        """Page the person, or with None, page with nobody on the roster to address."""
        ...

    def incident_changed(self, incident: Incident) -> None: ...


class IntakeAdapter(Protocol):
    """Turns one source's alert notifications into AlertEvents."""

    source_id: str

    def to_events(self, payload: Mapping[str, Any]) -> list[AlertEvent]: ...


class ActionAdapter(Protocol):
    """Applies AlertActions in one source system."""

    source_id: str
    capabilities: frozenset[SourceAction]

    def apply(self, action: AlertAction) -> AlertActionResult:
        """Apply the action at most once per action_id.

        Returns `skipped` for an action older than the last one applied to the same alert, and
        `not_supported` for an action outside `capabilities`.
        """
        ...
