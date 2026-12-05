"""The tools through AgentCore Gateway (#138): the agent's MCP client side, and the Cedar rules
AgentCore Policy checks at the Gateway (#139).

The Gateway is one MCP server for every source's tools. It names each tool `<target>___<tool>`,
and each target is a source namespace, so `cloudwatch-prod___query_metrics` becomes the core's
`cloudwatch-prod.query_metrics`. The Gateway checks the caller's IAM identity, so each request is
signed with SigV4 for the `bedrock-agentcore` service, with the process's own credentials.
"""

import json
from collections.abc import Generator, Mapping, Sequence
from typing import TYPE_CHECKING, Any

import boto3
import httpx2
from botocore.auth import SigV4Auth
from botocore.awsrequest import AWSRequest
from langchain_core.tools import BaseTool
from mcp.client.streamable_http import streamable_http_client

from incimesh.adapters.mcp_tools import Connector, Server, named_tools

if TYPE_CHECKING:
    from mcp.client._transport import Transport

SEPARATOR = "___"
"""Between a Gateway target's name and its tool's. Target names can't hold underscores."""

SERVICE = "bedrock-agentcore"


class SigV4(httpx2.Auth):
    """Signs each request with the session's current credentials, which may rotate."""

    requires_request_body = True

    def __init__(self, session: boto3.Session, region: str):
        self.session = session
        self.region = region

    def auth_flow(self, request: httpx2.Request) -> Generator[httpx2.Request, httpx2.Response]:
        credentials = self.session.get_credentials()
        if credentials is None:
            raise RuntimeError("no AWS credentials to sign the Gateway request with")
        signed = AWSRequest(
            method=request.method,
            url=str(request.url),
            data=request.content,
            headers={"Content-Type": request.headers.get("Content-Type", "application/json")},
        )
        SigV4Auth(credentials.get_frozen_credentials(), SERVICE, self.region).add_auth(signed)
        for name, value in signed.headers.items():
            request.headers[name] = value
        yield request


def gateway(url: str, session: boto3.Session, region: str) -> Connector:
    """A new signed connection to the Gateway for each MCP client, as each call opens its own."""

    def connect() -> "Transport":
        client = httpx2.AsyncClient(auth=SigV4(session, region), timeout=httpx2.Timeout(900))
        return streamable_http_client(url, http_client=client)

    return Connector(connect)


def core_name(name: str) -> str | None:
    """`<target>___<tool>` as `<target>.<tool>`; None for a tool of the Gateway's own."""
    target, _, tool = name.partition(SEPARATOR)
    return f"{target}.{tool}" if tool else None


def gateway_tools(server: Server) -> dict[str, list[BaseTool]]:
    """The Gateway's tools by namespace, each named `<namespace>.<tool>` as the core expects."""
    found: dict[str, list[BaseTool]] = {}
    for tool in named_tools(server, core_name):
        found.setdefault(tool.name.split(".", 1)[0], []).append(tool)
    return found


MAX_CONCURRENCY = 100
"""The most reserved concurrency `set_concurrency` may set, as AgentCore Policy enforces it."""

ACTION_RULES: dict[str, str] = {
    "rollback_deploy": "true",
    "toggle_feature_flag": "true",
    "set_concurrency": f"context.input.limit >= 1 && context.input.limit <= {MAX_CONCURRENCY}",
}
"""What each action needs at the Gateway besides the agent as its caller, a service in the
catalog and an approval ID. A mutating tool with no rule here is never permitted."""

PLACEHOLDERS = ("{{account}}", "{{gateway_arn}}", "{{agent_role}}", "{{lambdas_role}}")
"""Filled in by the agent stack, which knows them only once it has made them."""


def caller(role: str) -> str:
    """A Cedar condition: the call comes from a session of the role. Policy sees the assumed
    role's STS ARN as the principal's ID (checked 2026-12-04)."""
    session = f"arn:aws:sts::{{{{account}}}}:assumed-role/{role}"
    return f'(principal.id == "{session}" || principal.id like "{session}/*")'


def gateway_policies(
    targets: Mapping[str, Sequence[Mapping[str, Any]]], services: Sequence[str]
) -> dict[str, str]:
    """AgentCore Policy's Cedar statements, by policy name (#139). Read-only tools are permitted to
    the agent's and the Lambdas' roles; each mutating tool with a rule, only to the agent's, for a
    service in the catalog, with an approval ID. Nothing else is permitted."""
    resource = 'resource == AgentCore::Gateway::"{{gateway_arn}}"'
    agent, lambdas = caller("{{agent_role}}"), caller("{{lambdas_role}}")
    reads = [
        f'AgentCore::Action::"{target}{SEPARATOR}{tool["name"]}"'
        for target, tools in targets.items()
        for tool in tools
        if not tool["mutating"]
    ]
    policies = {
        "read_telemetry": (
            f"permit(principal is AgentCore::IamEntity, action in [{', '.join(reads)}], "
            f"{resource}) when {{ {agent} || {lambdas} }};"
        )
    }
    known = json.dumps(sorted(services))
    for target, tools in targets.items():
        for tool in tools:
            rule = ACTION_RULES.get(tool["name"])
            if not tool["mutating"] or rule is None:
                continue
            action = f"{target}{SEPARATOR}{tool['name']}"
            policies[action.replace("-", "_")] = (
                "permit(principal is AgentCore::IamEntity, "
                f'action == AgentCore::Action::"{action}", '
                f"{resource}) when {{ {agent} && {known}.contains(context.input.service) && "
                f'context.input.approval_id like "apr-*" && {rule} }};'
            )
    return policies
