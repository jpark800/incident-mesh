"""The tools through AgentCore Gateway (#138): the signed client, the tools Lambda and the targets.

The tool-server contract suite also runs through the Gateway path, with a fake Gateway that
behaves as the real one did in the spike (`gateway_tool_servers` in tests/contract/aws.py).
"""

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import boto3
import httpx2
import pytest
from langchain_core.tools import ToolException
from mcp.server.context import ServerRequestContext
from mcp.server.lowlevel import Server as LowLevelServer
from mcp.shared.exceptions import MCPError
from mcp.types import (
    CallToolRequestParams,
    CallToolResult,
    ListToolsResult,
    PaginatedRequestParams,
    Tool,
)

from incimesh.adapters.aws.gateway import SigV4, core_name, gateway_tools
from incimesh.adapters.local.simulator import (
    SERVICE_SCHEMA,
    Simulator,
    SqliteServiceStates,
    scenario_time,
)
from incimesh.adapters.local.sqlite import Database
from incimesh.app.aws import lambdas as aws_entry
from incimesh.app.composition import gateway_targets, tool_servers
from incimesh.app.config import load_sources
from incimesh.core.models import ProposedAction
from incimesh.core.scenario import load_scenario
from tests.helpers import ROOT

URL = "https://incimesh-tools-abc.gateway.bedrock-agentcore.us-east-2.amazonaws.com/mcp"


def test_each_request_is_signed_for_the_gateway():
    seen: list[httpx2.Request] = []

    def answer(request: httpx2.Request) -> httpx2.Response:
        seen.append(request)
        return httpx2.Response(200, json={})

    session = boto3.Session(
        aws_access_key_id="AKIDEXAMPLE", aws_secret_access_key="secret", region_name="us-east-2"
    )
    with httpx2.Client(
        auth=SigV4(session, "us-east-2"), transport=httpx2.MockTransport(answer)
    ) as c:
        c.post(URL, json={"jsonrpc": "2.0", "method": "tools/list"})

    [request] = seen
    authorization = request.headers["Authorization"]
    assert authorization.startswith("AWS4-HMAC-SHA256 Credential=AKIDEXAMPLE/")
    assert "/us-east-2/bedrock-agentcore/aws4_request" in authorization
    assert "X-Amz-Date" in request.headers
    assert json.loads(request.content) == {"jsonrpc": "2.0", "method": "tools/list"}


def test_gateway_names_become_namespaced_names():
    assert core_name("cloudwatch-prod___query_metrics") == "cloudwatch-prod.query_metrics"
    assert core_name("x_amz_bedrock_agentcore_search") is None


def test_each_namespace_is_a_target_with_its_tools():
    targets = gateway_targets(load_sources(ROOT / "config" / "aws" / "sources.yaml"))

    assert {name: [tool["name"] for tool in tools] for name, tools in targets.items()} == {
        "cloudwatch-prod": ["query_metrics", "query_logs"],
        "legacy-monitor": ["query_metrics"],
        "platform": [
            "list_recent_deploys",
            "rollback_deploy",
            "toggle_feature_flag",
            "set_concurrency",
        ],
    }
    assert [tool["name"] for tools in targets.values() for tool in tools if tool["mutating"]] == [
        "rollback_deploy",
        "toggle_feature_flag",
        "set_concurrency",
    ]
    logs = targets["cloudwatch-prod"][1]["inputSchema"]
    assert logs["required"] == ["service"]
    assert logs["properties"]["version"] == {"type": "string"}
    assert logs["properties"]["limit"] == {"type": "integer", "description": "Default: 20."}
    concurrency = targets["platform"][3]["inputSchema"]["properties"]["limit"]
    assert concurrency == {"type": "integer"}


def refuse(incident_id: str, action: ProposedAction, approval_id: str) -> bool:
    return False


@pytest.fixture
def lambda_servers(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Simulator:
    simulator = Simulator(
        SqliteServiceStates(Database(tmp_path / "sim.db", SERVICE_SCHEMA)), ROOT / "scenarios"
    )
    loaded = load_scenario(ROOT / "scenarios" / "bad-deploy-checkout.yaml")
    simulator.start(loaded, scenario_time(loaded))
    servers = aws_entry.by_tool(tool_servers(simulator, refuse).values())
    monkeypatch.setattr(aws_entry, "tool_servers", lambda: servers)
    return simulator


def invoke(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    context = SimpleNamespace(
        client_context=SimpleNamespace(custom={"bedrockAgentCoreToolName": name})
    )
    return aws_entry.tools(arguments, context)


def test_the_tools_lambda_answers_with_the_tools_mcp_result(lambda_servers: Simulator):
    answer = invoke(
        "cloudwatch-prod___query_metrics", {"service": "checkout", "metric": "error_rate"}
    )

    assert answer["isError"] is False
    [content] = answer["content"]
    assert content["type"] == "text"
    assert json.loads(content["text"])["metric"] == "error_rate"


def test_the_tools_lambda_reports_errors_as_results(lambda_servers: Simulator):
    unknown = invoke("cloudwatch-prod___query_metrics", {"service": "checkout", "metric": "nope"})
    refused = invoke(
        "platform___rollback_deploy",
        {
            "incident_id": "inc-1",
            "approval_id": "apr-1",
            "service": "checkout",
            "to_version": "v1.4.1",
        },
    )
    missing = invoke("platform___restart", {})

    assert unknown["isError"] and "no metric nope" in unknown["content"][0]["text"]
    assert refused["isError"] and "doesn't allow" in refused["content"][0]["text"]
    assert missing == {
        "content": [{"type": "text", "text": "no tool named restart"}],
        "isError": True,
    }
    assert lambda_servers.state("checkout").live_version == "v1.4.2"


def test_a_call_the_gateway_refuses_is_a_tool_error():
    """AgentCore Policy refuses with a JSON-RPC error, not an error result (checked 2026-12-04)."""
    refusal = "Tool Execution Denied: Tool call not allowed due to policy enforcement"

    async def list_tools(
        context: ServerRequestContext[Any], params: PaginatedRequestParams | None
    ) -> ListToolsResult:
        schema = {"type": "object", "properties": {"limit": {"type": "integer"}}}
        return ListToolsResult(tools=[Tool(name="platform___set_concurrency", input_schema=schema)])

    async def call_tool(
        context: ServerRequestContext[Any], params: CallToolRequestParams
    ) -> CallToolResult:
        raise MCPError(-20001, refusal)

    refusing = LowLevelServer("gateway", on_list_tools=list_tools, on_call_tool=call_tool)
    [tool] = gateway_tools(refusing)["platform"]

    with pytest.raises(ToolException, match=refusal):
        tool.invoke({"limit": 500})
