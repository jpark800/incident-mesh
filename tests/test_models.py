from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from incimesh.core.models import (
    ACTION_PARAMS,
    PARAMS_SCHEMA,
    Actor,
    AlertAction,
    Approval,
    Diagnosis,
    Principal,
    ProposedAction,
    Resolution,
)

ROOT = Path(__file__).resolve().parent.parent
NOW = datetime(2026, 11, 24, 14, 5, tzinfo=UTC)


def action(**changes: object) -> AlertAction:
    fields: dict[str, object] = {
        "action_id": "act-1",
        "sequence": 1,
        "incident_id": "inc-1",
        "source": "legacy-monitor",
        "source_alert_id": "chk-1",
        "action": "acknowledge",
        "actor": Actor(type="human", id="user-1"),
        "cause_event_id": "evt-1",
    }
    return AlertAction.model_validate(fields | changes)


def test_silence_requires_an_approval_and_an_end_time():
    with pytest.raises(ValidationError, match="silence requires"):
        action(action="silence", silence_until=NOW)
    with pytest.raises(ValidationError, match="silence requires"):
        action(action="silence", approval_id="apr-1")
    assert action(action="silence", approval_id="apr-1", silence_until=NOW).action == "silence"


def test_params_hash_ignores_key_order_but_not_values():
    a = ProposedAction(name="rollback_deploy", params={"service": "checkout", "to_version": "v1"})
    b = ProposedAction(name="rollback_deploy", params={"to_version": "v1", "service": "checkout"})
    c = ProposedAction(name="rollback_deploy", params={"service": "checkout", "to_version": "v2"})
    assert a.params_hash() == b.params_hash() != c.params_hash()


def test_approval_matches_only_its_incident_action_and_parameters():
    rollback = ProposedAction(name="rollback_deploy", params={"to_version": "v1.4.1"})
    approval = Approval(
        id="apr-1",
        incident_id="inc-1",
        action_name="rollback_deploy",
        params_hash=rollback.params_hash(),
        approver=Principal(type="human", id="user-1"),
        policy_id="default",
        policy_version=1,
        created_at=NOW,
        expires_at=NOW + timedelta(minutes=30),
    )
    assert approval.matches("inc-1", rollback)
    assert not approval.matches("inc-2", rollback)
    assert not approval.matches(
        "inc-1", rollback.model_copy(update={"params": {"to_version": "v1"}})
    )
    assert not approval.matches("inc-1", rollback.model_copy(update={"name": "set_concurrency"}))


@pytest.mark.parametrize("path", sorted((ROOT / "data" / "incidents").glob("*.md")), ids=str)
def test_every_seed_incident_is_a_valid_resolution(path: Path):
    resolution = Resolution.from_markdown(path.read_text())
    assert resolution.id == path.stem
    assert "## Resolution" in resolution.body


def test_the_params_schema_models_fill_in_covers_every_actions_parameters():
    fields = {name for params in ACTION_PARAMS.values() for name in params.model_fields}

    assert set(PARAMS_SCHEMA["properties"]) == fields
    assert set(PARAMS_SCHEMA["required"]) == fields


def test_parameters_a_model_leaves_null_are_dropped():
    action = ProposedAction.model_validate(
        {
            "name": "rollback_deploy",
            "params": {
                "service": "checkout",
                "to_version": "v1.4.1",
                "flag": None,
                "enabled": None,
                "limit": None,
            },
        }
    )

    assert action.params == {"service": "checkout", "to_version": "v1.4.1"}
    assert action.problem("checkout") is None


def test_the_diagnosis_schema_suits_strict_structured_output():
    def objects(schema: Any) -> list[dict[str, Any]]:
        if isinstance(schema, dict):
            found = [schema] if schema.get("type") == "object" else []
            return found + [o for value in schema.values() for o in objects(value)]
        if isinstance(schema, list):
            return [o for value in schema for o in objects(value)]
        return []

    for obj in objects(Diagnosis.model_json_schema()):
        assert obj["additionalProperties"] is False
        assert set(obj["required"]) == set(obj["properties"])
