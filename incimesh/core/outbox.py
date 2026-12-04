"""Delivers AlertActions from the outbox to each source's action adapter."""

from collections.abc import Callable, Mapping
from datetime import datetime

from incimesh.core.models import (
    SYSTEM,
    AlertAction,
    AlertActionResult,
    IncidentEvent,
    new_id,
    utc_now,
)
from incimesh.core.ports import ActionAdapter, EventStore


def deliver(
    store: EventStore,
    adapters: Mapping[str, ActionAdapter],
    action: AlertAction,
    clock: Callable[[], datetime] = utc_now,
) -> None:
    """Apply the action through its source's adapter, record the result and mark it delivered.
    Locally the worker delivers the outbox in turn; on AWS each action arrives on its own."""
    try:
        result = adapters[action.source].apply(action)
    except Exception as error:  # a failing source must not hold up the others
        result = AlertActionResult(
            action_id=action.action_id,
            incident_id=action.incident_id,
            source=action.source,
            source_alert_id=action.source_alert_id,
            status="failed",
            detail=repr(error),
            at=clock(),
        )
    store.append_event(
        IncidentEvent(
            id=new_id("evt"),
            incident_id=action.incident_id,
            type="alert_action_result",
            at=clock(),
            actor=SYSTEM,
            data={"action": action.action, **result.model_dump(mode="json")},
        )
    )
    store.mark_delivered(action.action_id)


def deliver_pending(
    store: EventStore,
    adapters: Mapping[str, ActionAdapter],
    clock: Callable[[], datetime] = utc_now,
) -> list[AlertAction]:
    """Deliver every pending action and return the actions delivered."""
    pending = store.pending_actions()
    for action in pending:
        deliver(store, adapters, action, clock)
    return pending
