"""The approval gate: who may approve, issuing approvals, and the checks mutating tools run.

Approvals are bound to one incident, action name and parameter hash, used once and expire.
The proposer never approves its own proposal, whatever the policy says.
"""

import hashlib
import json
from collections.abc import Sequence
from datetime import datetime, timedelta

from incimesh.core.models import (
    DEFAULT_POLICY,
    AlertAction,
    Approval,
    ApprovalPolicy,
    Principal,
    ProposedAction,
    RosterEntry,
    new_id,
)
from incimesh.core.ports import EventStore

PROPOSER = Principal(type="agent", id="investigator")
"""The investigation agent, which proposes every action."""

APPROVAL_TTL = timedelta(minutes=30)


class NotAllowed(Exception):
    """The principal may not approve this action."""


def may_approve(
    policy: ApprovalPolicy, principal: Principal, roster: Sequence[RosterEntry]
) -> bool:
    on_roster = principal.type == "human" and principal.id in {p.name for p in roster}
    return principal.type in policy.approver_types and (not policy.roster_only or on_roster)


def issue_approval(
    incident_id: str,
    action: ProposedAction,
    approver: Principal,
    roster: Sequence[RosterEntry],
    now: datetime,
    policy: ApprovalPolicy = DEFAULT_POLICY,
    proposer: Principal = PROPOSER,
) -> Approval:
    if approver == proposer:
        raise NotAllowed(f"{approver.id} proposed {action.name} and can't approve it")
    if not may_approve(policy, approver, roster):
        raise NotAllowed(f"policy {policy.id} doesn't allow {approver.id} to approve {action.name}")
    return Approval(
        id=new_id("apr"),
        incident_id=incident_id,
        action_name=action.name,
        params_hash=action.params_hash(),
        approver=approver,
        policy_id=policy.id,
        policy_version=policy.version,
        created_at=now,
        expires_at=now + APPROVAL_TTL,
    )


def use_action_approval(
    store: EventStore, approval_id: str, incident_id: str, action: ProposedAction, now: datetime
) -> bool:
    """Use up the approval. True only if it exists, is unused, unexpired and matches the action."""
    approval = store.use_approval(approval_id, now)
    return (
        approval is not None and approval.matches(incident_id, action) and now < approval.expires_at
    )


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
