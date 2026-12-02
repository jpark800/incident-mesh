import json
from typing import Any, Protocol

from mcp.server.mcpserver import MCPServer

from incimesh.mcp_servers import reported


class MetricsBackend(Protocol):
    def metrics(self, service: str, metric: str) -> list[dict[str, Any]]: ...


def server(backend: MetricsBackend) -> MCPServer:
    def query_metrics(service: str, metric: str) -> str:
        """A service's metric as points, oldest first: error_rate (a fraction), latency_p99 (ms),
        invocations (per second), and others the service reports. An unknown name lists them."""
        points = reported(backend.metrics, service, metric)
        return json.dumps({"service": service, "metric": metric, "points": points})

    mcp = MCPServer("metrics")
    mcp.add_tool(query_metrics)
    return mcp
