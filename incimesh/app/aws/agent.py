"""The agent on AgentCore Runtime: it runs investigation jobs (#12, #116).

The jobs Lambda sends each job as a request, in the incident's own session. The runtime is built
at the first request, since the OpenRouter key is read with the workload token that AgentCore
Runtime passes with each request (#120). The zip's `main.py` starts the app.
"""

import threading
from collections.abc import Callable
from typing import Any, Protocol, cast

from bedrock_agentcore import BedrockAgentCoreApp
from bedrock_agentcore.runtime.context import BedrockAgentCoreContext

from incimesh.app.aws.lambdas import aws_config, with_secrets
from incimesh.app.composition import Runtime, build

app = BedrockAgentCoreApp()
lock = threading.Lock()
built: list[Runtime] = []


def runtime() -> Runtime:
    with lock:
        if not built:
            token = BedrockAgentCoreContext.get_workload_access_token()
            if token is None:
                raise RuntimeError("no workload token: invoke the agent with a runtimeUserId")
            config, aws = aws_config()
            built.append(build(with_secrets(config, aws, token)))
        return built[0]


def investigate(payload: dict[str, Any]) -> dict[str, str]:
    """Run one job: investigate, resume after an approval, or write back a closed incident."""
    runtime().investigator.handle({key: str(value) for key, value in payload.items()})
    return {"status": "done"}


class Entrypoints(Protocol):
    """The SDK types `entrypoint` with a bare `Callable`; this is the signature used here."""

    def entrypoint(self, func: Callable[[dict[str, Any]], dict[str, str]]) -> object: ...


cast(Entrypoints, app).entrypoint(investigate)
