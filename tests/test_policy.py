"""AgentCore Policy's rules (#139), checked with Cedar's own engine: the statements the agent stack
applies, with the names it fills in, against calls the Gateway would ask about."""

from typing import Any

import cedarpy
import pytest

from incimesh.adapters.aws.gateway import gateway_policies
from incimesh.app.composition import gateway_targets
from incimesh.app.config import load_sources
from tests.helpers import ROOT

GATEWAY = "arn:aws:bedrock-agentcore:us-east-2:111122223333:gateway/incimesh-tools-abc"
NAMES = {
    "{{account}}": "111122223333",
    "{{gateway_arn}}": GATEWAY,
    "{{agent_role}}": "incimesh-agent",
    "{{lambdas_role}}": "incimesh-lambdas",
}
AGENT = "arn:aws:sts::111122223333:assumed-role/incimesh-agent/session-1"
LAMBDAS = "arn:aws:sts::111122223333:assumed-role/incimesh-lambdas/incimesh-api"
SOMEONE = "arn:aws:sts::111122223333:assumed-role/Admin/person"
APPROVED = {"incident_id": "inc-1", "approval_id": "apr-0a1b2c3d"}


def policies(targets: dict[str, list[dict[str, Any]]] | None = None) -> str:
    catalog = load_sources(ROOT / "config" / "aws" / "sources.yaml")
    statements = gateway_policies(targets or gateway_targets(catalog), list(catalog.services))
    text = "\n".join(statements.values())
    for placeholder, value in NAMES.items():
        text = text.replace(placeholder, value)
    return text


def allowed(caller: str, action: str, arguments: dict[str, Any], rules: str | None = None) -> bool:
    request = {
        "principal": f'AgentCore::IamEntity::"{caller}"',
        "action": f'AgentCore::Action::"{action}"',
        "resource": f'AgentCore::Gateway::"{GATEWAY}"',
        "context": {"input": arguments},
    }
    entity = {"uid": {"type": "AgentCore::IamEntity", "id": caller}, "attrs": {"id": caller}}
    result = cedarpy.is_authorized(request, rules or policies(), [entity | {"parents": []}])
    assert not result.diagnostics.errors, result.diagnostics.errors
    return result.decision == cedarpy.Decision.Allow


@pytest.mark.parametrize(("caller", "expected"), [(AGENT, True), (LAMBDAS, True), (SOMEONE, False)])
def test_only_incimeshs_roles_read_telemetry(caller: str, expected: bool):
    metrics = {"service": "checkout", "metric": "error_rate"}
    assert allowed(caller, "cloudwatch-prod___query_metrics", metrics) is expected
    assert allowed(caller, "legacy-monitor___query_metrics", metrics) is expected
    assert allowed(caller, "platform___list_recent_deploys", {"service": "checkout"}) is expected


def test_a_role_named_like_the_agents_is_not_the_agent():
    lookalike = "arn:aws:sts::111122223333:assumed-role/incimesh-agent-copy/session-1"
    other_account = "arn:aws:sts::444455556666:assumed-role/incimesh-agent/session-1"
    rollback = APPROVED | {"service": "checkout", "to_version": "v1.4.1"}
    assert not allowed(lookalike, "platform___rollback_deploy", rollback)
    assert not allowed(other_account, "platform___rollback_deploy", rollback)


@pytest.mark.parametrize(
    ("action", "arguments"),
    [
        ("platform___rollback_deploy", {"service": "checkout", "to_version": "v1.4.1"}),
        ("platform___toggle_feature_flag", {"service": "checkout", "flag": "f", "enabled": False}),
        ("platform___set_concurrency", {"service": "checkout", "limit": 5}),
    ],
)
def test_only_the_agent_acts_on_a_known_service_with_an_approval(
    action: str, arguments: dict[str, Any]
):
    assert allowed(AGENT, action, APPROVED | arguments)
    assert not allowed(LAMBDAS, action, APPROVED | arguments)
    assert not allowed(SOMEONE, action, APPROVED | arguments)
    assert not allowed(AGENT, action, APPROVED | arguments | {"service": "payments"})
    assert not allowed(AGENT, action, APPROVED | arguments | {"approval_id": "made-up"})


@pytest.mark.parametrize(("limit", "expected"), [(0, False), (1, True), (100, True), (101, False)])
def test_concurrency_stays_within_its_limits(limit: int, expected: bool):
    arguments = APPROVED | {"service": "checkout", "limit": limit}
    assert allowed(AGENT, "platform___set_concurrency", arguments) is expected


def test_a_mutating_tool_without_a_rule_is_never_permitted():
    catalog = load_sources(ROOT / "config" / "aws" / "sources.yaml")
    targets = gateway_targets(catalog)
    restart = {"name": "restart_service", "mutating": True, "description": "", "inputSchema": {}}
    targets["platform"] = [*targets["platform"], restart]

    rules = policies(targets)

    assert "restart_service" not in rules
    assert not allowed(
        AGENT, "platform___restart_service", APPROVED | {"service": "checkout"}, rules
    )


def test_tools_outside_the_gateway_are_denied():
    assert not allowed(AGENT, "platform___delete_everything", {"service": "checkout"})
