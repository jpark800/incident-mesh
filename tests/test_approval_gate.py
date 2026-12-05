"""The approval gate: who may approve, and approvals that are fabricated, mismatched, expired or
reused never let a mutating tool act."""

from pathlib import Path

import pytest

from incimesh.adapters.local.sqlite import Database, SqliteEventStore
from incimesh.core.approvals import (
    APPROVAL_TTL,
    PROPOSER,
    NotAllowed,
    issue_approval,
    use_action_approval,
)
from incimesh.core.lifecycle import InvalidTransition
from incimesh.core.models import (
    DEFAULT_POLICY,
    Actor,
    ApprovalPolicy,
    Principal,
    ProposedAction,
    RosterEntry,
)
from tests.helpers import NOW, Clock, current, events, fire, local_runtime, settle, simulator, types

ANA = Principal(type="human", id="Ana")
ROSTER = [RosterEntry(name="Ana"), RosterEntry(name="Ben")]
ROLLBACK = ProposedAction(
    name="rollback_deploy", params={"service": "checkout", "to_version": "v1.4.1"}
)
ANYONE = ApprovalPolicy(
    id="anyone", version=1, approver_types=frozenset({"human", "agent"}), roster_only=False
)


@pytest.fixture
def store(tmp_path: Path) -> SqliteEventStore:
    return SqliteEventStore(Database(tmp_path / "incimesh.db"))


def approved(store: SqliteEventStore, action: ProposedAction = ROLLBACK) -> str:
    approval = issue_approval("inc-1", action, ANA, ROSTER, NOW)
    store.add_approval(approval)
    return approval.id


def test_a_matching_approval_works_once(store: SqliteEventStore):
    approval_id = approved(store)

    assert use_action_approval(store, approval_id, "inc-1", ROLLBACK, NOW)
    assert not use_action_approval(store, approval_id, "inc-1", ROLLBACK, NOW)


def test_a_fabricated_approval_fails(store: SqliteEventStore):
    assert not use_action_approval(store, "apr-0f1e2d3c", "inc-1", ROLLBACK, NOW)


@pytest.mark.parametrize(
    ("incident_id", "action"),
    [
        ("inc-2", ROLLBACK),
        (
            "inc-1",
            ROLLBACK.model_copy(update={"params": ROLLBACK.params | {"to_version": "v1.4.0"}}),
        ),
        (
            "inc-1",
            ProposedAction(name="set_concurrency", params={"service": "checkout", "limit": 0}),
        ),
    ],
    ids=["other incident", "other parameters", "other action"],
)
def test_a_mismatched_approval_fails_and_is_used_up(
    store: SqliteEventStore, incident_id: str, action: ProposedAction
):
    approval_id = approved(store)

    assert not use_action_approval(store, approval_id, incident_id, action, NOW)
    assert not use_action_approval(store, approval_id, "inc-1", ROLLBACK, NOW)


def test_an_expired_approval_fails(store: SqliteEventStore):
    approval_id = approved(store)

    assert not use_action_approval(store, approval_id, "inc-1", ROLLBACK, NOW + APPROVAL_TTL)


def test_only_humans_on_the_roster_may_approve_under_the_default_policy():
    for principal in (
        Principal(type="human", id="Mallory"),
        Principal(type="agent", id="helper"),
        Principal(type="policy", id="auto"),
    ):
        with pytest.raises(NotAllowed):
            issue_approval("inc-1", ROLLBACK, principal, ROSTER, NOW, DEFAULT_POLICY)


def test_the_proposer_never_approves_whatever_the_policy_says():
    issue_approval("inc-1", ROLLBACK, Principal(type="agent", id="helper"), ROSTER, NOW, ANYONE)

    with pytest.raises(NotAllowed, match="proposed rollback_deploy and can't approve it"):
        issue_approval("inc-1", ROLLBACK, PROPOSER, ROSTER, NOW, ANYONE)


def test_the_investigation_agent_cannot_approve_through_the_lifecycle(tmp_path: Path):
    runtime = local_runtime(tmp_path)
    incident = fire(runtime, "bad-deploy-checkout")
    settle(runtime)

    with pytest.raises(NotAllowed):
        runtime.lifecycle.approve(incident.id, PROPOSER)
    with pytest.raises(NotAllowed):
        runtime.lifecycle.approve(incident.id, Principal(type="human", id="Mallory"))

    assert "approved" not in types(runtime, incident.id)
    assert current(runtime, incident.id).investigation_status == "awaiting_decision"


def test_approving_needs_a_proposal_awaiting_a_decision(tmp_path: Path):
    runtime = local_runtime(tmp_path)
    incident = fire(runtime, "bad-deploy-checkout")

    with pytest.raises(InvalidTransition, match="no action awaiting a decision"):
        runtime.lifecycle.approve(incident.id, ANA)

    settle(runtime)
    runtime.lifecycle.approve(incident.id, ANA)
    with pytest.raises(InvalidTransition):
        runtime.lifecycle.approve(incident.id, ANA)


def test_approving_an_unacknowledged_incident_acknowledges_it(tmp_path: Path):
    clock = Clock()
    runtime = local_runtime(tmp_path, clock=clock)
    incident = fire(runtime, "bad-deploy-checkout")
    settle(runtime)
    assert current(runtime, incident.id).state == "open"

    runtime.lifecycle.approve(incident.id, ANA)

    acknowledged = current(runtime, incident.id)
    assert (acknowledged.state, acknowledged.investigation_status) == ("acknowledged", "running")
    [approval] = events(runtime, incident.id, "approved")
    assert approval.actor == Actor(type="human", id="Ana")
    queued = runtime.store.pending_actions()
    assert {(a.source, a.action) for a in queued} == {
        ("alertmanager", "acknowledge"),
        ("legacy-monitor", "acknowledge"),
    }
    assert {a.cause_event_id for a in queued} == {approval.id}
    clock.advance(11)
    runtime.tick()
    assert "escalated" not in types(runtime, incident.id)


def test_a_mutating_tool_rechecks_the_approval_itself(tmp_path: Path):
    runtime = local_runtime(tmp_path)
    incident = fire(runtime, "bad-deploy-checkout")
    settle(runtime)
    _, approval = runtime.lifecycle.approve(incident.id, ANA)
    assert use_action_approval(runtime.store, approval.id, incident.id, ROLLBACK, NOW)

    settle(runtime)

    [failed] = events(runtime, incident.id, "action_result")
    assert not failed.data["succeeded"] and "doesn't allow" in failed.data["detail"]
    assert simulator(runtime).state("checkout").live_version == "v1.4.2"
    assert current(runtime, incident.id).investigation_status == "awaiting_decision"
