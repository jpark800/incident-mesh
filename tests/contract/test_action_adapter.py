import pytest

from incimesh.core.models import Actor, AlertAction
from tests.contract.harness import ActionHarness


def source_action(harness: ActionHarness, action_id: str, sequence: int, name: str) -> AlertAction:
    return AlertAction.model_validate(
        {
            "action_id": action_id,
            "sequence": sequence,
            "incident_id": "inc-1",
            "source": harness.adapter.source_id,
            "source_alert_id": "alert-1",
            "action": name,
            "actor": Actor(type="human", id="user-1"),
            "cause_event_id": "evt-1",
        }
    )


def test_actions_apply_once_and_never_out_of_order(action_adapter: ActionHarness):
    name = sorted(action_adapter.adapter.capabilities - {"silence"})[0]
    apply = action_adapter.adapter.apply

    assert apply(source_action(action_adapter, "act-2", 2, name)).status == "applied"
    assert apply(source_action(action_adapter, "act-2", 2, name)).status == "applied"
    assert apply(source_action(action_adapter, "act-1", 1, name)).status == "skipped"
    assert action_adapter.applied() == ["act-2"]


def test_unsupported_actions_are_reported(action_adapter: ActionHarness):
    unsupported = {"acknowledge", "resolve", "annotate"} - action_adapter.adapter.capabilities
    if not unsupported:
        pytest.skip("this source supports every action that needs no approval")

    action = source_action(action_adapter, "act-1", 1, min(unsupported))

    assert action_adapter.adapter.apply(action).status == "not_supported"
    assert action_adapter.applied() == []
