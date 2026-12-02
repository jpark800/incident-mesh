"""Every implementation of the tool servers offers the same tools, and the mutating ones refuse
to act without an approval for exactly that action."""

import json
from datetime import timedelta

import pytest
from langchain_core.tools import ToolException

from incimesh.core.approvals import issue_approval
from incimesh.core.models import Principal, ProposedAction, RosterEntry
from incimesh.core.tools import ToolRegistry
from tests.contract.harness import AT, ToolServerHarness

ANA = Principal(type="human", id="Ana")
ROLLBACK = ProposedAction(
    name="rollback_deploy", params={"service": "checkout", "to_version": "v1.4.1"}
)


def tool(harness: ToolServerHarness, name: str):
    return next(t for t in harness.tools if t.name.endswith(f".{name}"))


def approve(harness: ToolServerHarness, action: ProposedAction = ROLLBACK, minutes: float = 0):
    approval = issue_approval(
        "inc-1", action, ANA, [RosterEntry(name="Ana")], AT - timedelta(minutes=minutes)
    )
    harness.store.add_approval(approval)
    return approval.id


def test_tools_are_namespaced_and_classified(tool_servers: ToolServerHarness):
    registry = ToolRegistry()
    kinds = {t.name: registry.kind(t.name) for t in tool_servers.tools}

    assert all("." in name for name in kinds)
    assert sorted(n.split(".")[1] for n, k in kinds.items() if k == "read_only") == [
        "list_recent_deploys",
        "query_logs",
        "query_metrics",
        "query_metrics",
    ]
    assert sorted(n.split(".")[1] for n, k in kinds.items() if k == "mutating") == [
        "rollback_deploy",
        "set_concurrency",
        "toggle_feature_flag",
    ]


def test_telemetry_tools_answer_with_json(tool_servers: ToolServerHarness):
    metrics = json.loads(
        tool(tool_servers, "query_metrics").invoke({"service": "checkout", "metric": "error_rate"})
    )
    logs = json.loads(
        tool(tool_servers, "query_logs").invoke({"service": "checkout", "errors_only": True})
    )
    deploys = json.loads(tool(tool_servers, "list_recent_deploys").invoke({"service": "checkout"}))

    assert metrics["points"][0].keys() == {"at", "value"}
    assert logs["counts"]["version"] == {"v1.4.2": logs["matched"]}
    slow = json.loads(
        tool(tool_servers, "query_logs").invoke({"service": "checkout", "min_latency_ms": 650})
    )
    assert 0 < slow["matched"] < slow["of"]
    assert all(line["latency_ms"] >= 650 for line in slow["lines"])
    assert deploys[-1]["version"] == "v1.4.2"
    with pytest.raises(ToolException, match="no metric"):
        tool(tool_servers, "query_metrics").invoke({"service": "checkout", "metric": "nope"})


def test_a_mutating_tool_acts_only_on_a_matching_approval(tool_servers: ToolServerHarness):
    rollback = tool(tool_servers, "rollback_deploy")
    call = ROLLBACK.params | {"incident_id": "inc-1"}

    with pytest.raises(ToolException, match="doesn't allow"):
        rollback.invoke(call | {"approval_id": "apr-fabricated"})
    with pytest.raises(ToolException, match="doesn't allow"):
        rollback.invoke(call | {"to_version": "v1.4.0", "approval_id": approve(tool_servers)})
    assert tool_servers.live_version() == "v1.4.2"

    assert (
        rollback.invoke(call | {"approval_id": approve(tool_servers)}) == "checkout now runs v1.4.1"
    )
    assert tool_servers.live_version() == "v1.4.1"
