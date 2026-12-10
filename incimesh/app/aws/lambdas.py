"""Entry points on AWS: the Lambda handlers, and the call that runs a job on the agent.

| Lambda | Handler | Trigger |
| :--- | :--- | :--- |
| API | `api` | API Gateway: the dashboard API, decisions and Slack's clicks |
| Intake | `api` | API Gateway: `POST /api/intake/{source}`, the sources' webhooks |
| Jobs | `jobs` | The jobs queue: timers, Slack clicks, later alerts and investigations |
| Action adapters | `actions` | Each source's EventBridge rule: one new outbox action |
| Alarms | `alarms` | A CloudWatch source's SNS topic: an alarm's state change |
| Tools | `tools` | AgentCore Gateway: one call to a telemetry or action tool (#138) |

The agent itself is `incimesh.app.aws.agent`. Every process reads the OpenRouter key from AgentCore
Identity (#120): the agent with the workload identity AgentCore Runtime gives each request, and
the Lambdas with a workload identity of their own. Slack's secrets and the intake token come from
SSM Parameter Store. The tools Lambda needs none of them: it builds only the tool servers.
"""

import json
import os
from collections.abc import Callable, Iterable, Mapping
from functools import cache
from typing import TYPE_CHECKING, Any

import boto3
from botocore.config import Config as BotoConfig
from mangum import Mangum
from mcp.types import CallToolResult
from pydantic import SecretStr

from incimesh.adapters.aws.gateway import SEPARATOR
from incimesh.adapters.aws.jobs import job_from
from incimesh.adapters.mcp_tools import blocking, client, list_tools
from incimesh.app.composition import Job, Runtime, aws_tool_servers, build
from incimesh.app.config import AwsResources, Config
from incimesh.app.main import create_app
from incimesh.core.models import AlertAction

if TYPE_CHECKING:
    from mcp.server.mcpserver import MCPServer
    from types_boto3_bedrock_agentcore.client import BedrockAgentCoreClient
    from types_boto3_ssm.client import SSMClient

SYSTEM_USER = "incimesh-system"
"""The user the jobs Lambda runs investigations as, which gives the agent a workload token."""
SECRETS = {
    "slack-bot-token": "slack_bot_token",
    "slack-signing-secret": "slack_signing_secret",
    "intake-token": "intake_token",
}
"""SSM parameter names, under the configured prefix, and the settings they fill."""


def identity(aws: AwsResources) -> "BedrockAgentCoreClient":
    return boto3.client("bedrock-agentcore", region_name=aws.region)


def with_secrets(config: Config, aws: AwsResources, workload_token: str) -> Config:
    """The configuration with its secrets filled in."""
    key = identity(aws).get_resource_api_key(
        workloadIdentityToken=workload_token, resourceCredentialProviderName=aws.key_provider
    )["apiKey"]
    ssm: SSMClient = boto3.client("ssm", region_name=aws.region)
    found: dict[str, Any] = {"openrouter_api_key": SecretStr(key)}
    for page in ssm.get_paginator("get_parameters_by_path").paginate(
        Path=aws.ssm_prefix, WithDecryption=True
    ):
        for parameter in page["Parameters"]:
            setting = SECRETS.get(parameter.get("Name", "").rsplit("/", 1)[-1])
            value = parameter.get("Value")
            if setting is not None and value:
                found[setting] = SecretStr(value)
    return config.model_copy(update=found)


def aws_config() -> tuple[Config, AwsResources]:
    config = Config.from_env(os.environ)
    if config.aws is None:
        raise ValueError("set INCIMESH_PROFILE=aws and the INCIMESH_AWS_* variables")
    return config, config.aws


@cache
def lambda_runtime() -> Runtime:
    """One runtime per Lambda container, reading the key with the Lambda's workload identity."""
    config, aws = aws_config()
    if aws.workload_name is None:
        raise ValueError("a Lambda reads the OpenRouter key with INCIMESH_AWS_WORKLOAD_NAME")
    token = identity(aws).get_workload_access_token(workloadName=aws.workload_name)
    return build(with_secrets(config, aws, token["workloadAccessToken"]))


@cache
def asgi() -> Callable[[dict[str, Any], Any], dict[str, Any]]:
    return Mangum(create_app(lambda_runtime(), background=False), lifespan="off")


def api(event: dict[str, Any], context: Any) -> dict[str, Any]:
    return asgi()(event, context)


def session_id(incident_id: str) -> str:
    """One AgentCore session per incident, so its jobs reuse a warm agent. IDs need 33 or more
    characters."""
    return f"incimesh-investigation-{incident_id}".ljust(33, "-")


def run_on_agent(aws: AwsResources, job: Job) -> None:
    """Run an investigation job on the agent and wait for it. A request may run 15 minutes
    without sending a byte (checked 2026-12-03), and a cut-short run carries on from its
    checkpoint the next time, so a failure raises for SQS to retry."""
    client: BedrockAgentCoreClient = boto3.client(
        "bedrock-agentcore",
        region_name=aws.region,
        config=BotoConfig(read_timeout=900, retries={"max_attempts": 1}),
    )
    if aws.agent_runtime_arn is None:
        raise ValueError("the jobs Lambda runs investigations with INCIMESH_AWS_AGENT_RUNTIME_ARN")
    response = client.invoke_agent_runtime(
        agentRuntimeArn=aws.agent_runtime_arn,
        runtimeSessionId=session_id(job["incident_id"]),
        runtimeUserId=SYSTEM_USER,
        payload=json.dumps(dict(job)).encode(),
    )
    result = json.loads(response["response"].read() or b"{}")
    if response["statusCode"] != 200 or result.get("status") != "done":
        raise RuntimeError(f"the agent didn't finish job {dict(job)}: {result}")


def jobs(event: dict[str, Any], context: Any) -> None:
    """One job per message. A failure raises, so SQS tries the job again and, after the last try,
    moves it to the dead-letter queue."""
    runtime = lambda_runtime()
    for record in event["Records"]:
        job = job_from(record["body"])
        if "job" in job and runtime.config.aws is not None:
            run_on_agent(runtime.config.aws, job)
        else:
            runtime.run_job(job)


def actions(event: dict[str, Any], context: Any) -> None:
    """A new outbox action: the table's stream item, passed on by the Pipe and its source's rule."""
    image = event["detail"]["dynamodb"]["NewImage"]
    lambda_runtime().deliver(AlertAction.model_validate_json(image["data"]["S"]))


def alarms(event: dict[str, Any], context: Any) -> None:
    """CloudWatch alarm notifications, each from the SNS topic of the CloudWatch source it names
    with `topic` in the sources file. A failure raises, so Lambda tries the notification again."""
    runtime = lambda_runtime()
    topics = {
        str((source.model_extra or {}).get("topic")): source.id
        for source in runtime.sources
        if source.type == "cloudwatch"
    }
    for record in event["Records"]:
        topic = record["Sns"]["TopicArn"].rsplit(":", 1)[-1]
        if topic not in topics:
            raise ValueError(f"no CloudWatch source in the sources file has the topic {topic}")
        runtime.receive_webhook(topics[topic], json.loads(record["Sns"]["Message"]))


def by_tool(servers: Iterable["MCPServer[Any]"]) -> dict[str, "MCPServer[Any]"]:
    """Each tool's server, by the tool's name."""
    return {tool.name: server for server in servers for tool in list_tools(server)}


@cache
def tool_servers() -> dict[str, "MCPServer[Any]"]:
    config, aws = aws_config()
    return by_tool(aws_tool_servers(config, aws).values())


def tool_result(
    servers: Mapping[str, "MCPServer[Any]"], name: str, arguments: dict[str, Any]
) -> dict[str, Any]:
    """The tool's MCP result, as the Gateway passes it on: its content, and whether it failed."""
    server = servers.get(name)
    if server is None:
        return {"content": [{"type": "text", "text": f"no tool named {name}"}], "isError": True}

    async def call() -> CallToolResult:
        async with client(server) as session:
            return await session.call_tool(name, arguments)

    result = blocking(call)
    content = [
        part.model_dump(mode="json", by_alias=True, exclude_none=True) for part in result.content
    ]
    return {"content": content, "isError": result.is_error}


def tools(event: dict[str, Any], context: Any) -> dict[str, Any]:
    """One tool call from AgentCore Gateway: the event holds the tool's arguments, and the context
    names the tool as `<target>___<tool>`. It answers with the MCP result itself, which the Gateway
    passes on unchanged; a raised error would reach the agent only as "An internal error occurred"
    (checked 2026-12-04), so a tool's error is an error result instead."""
    name = context.client_context.custom["bedrockAgentCoreToolName"].partition(SEPARATOR)[2]
    return tool_result(tool_servers(), name, event)
