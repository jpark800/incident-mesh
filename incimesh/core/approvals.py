"""Approval checks that live outside the investigation, such as the one every silence needs."""

import hashlib
import json
from datetime import datetime

from incimesh.core.models import AlertAction
from incimesh.core.ports import EventStore


def silence_hash(source: str, source_alert_id: str, until: datetime) -> str:
    params = {"source": source, "source_alert_id": source_alert_id, "until": until.isoformat()}
    canonical = json.dumps(params, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


def use_silence_approval(store: EventStore, action: AlertAction, now: datetime) -> bool:
    """Use up the silence's approval. True only if it exists, is unused, unexpired and matches."""
    if action.approval_id is None or action.silence_until is None:
        return False
    approval = store.use_approval(action.approval_id, now)
    return (
        approval is not None
        and approval.incident_id == action.incident_id
        and approval.action_name == "silence"
        and approval.params_hash
        == silence_hash(action.source, action.source_alert_id, action.silence_until)
        and now < approval.expires_at
    )
