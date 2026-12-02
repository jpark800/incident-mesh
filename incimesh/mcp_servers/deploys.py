import json
from typing import Any, Protocol

from mcp.server.mcpserver import MCPServer

from incimesh.mcp_servers import reported


class DeploysBackend(Protocol):
    def deploys(self, service: str) -> list[dict[str, Any]]: ...


def server(backend: DeploysBackend) -> MCPServer:
    def list_recent_deploys(service: str, limit: int = 5) -> str:
        """A service's most recent deploys and rollbacks, oldest first."""
        return json.dumps(reported(backend.deploys, service)[-limit:])

    mcp = MCPServer("deploys")
    mcp.add_tool(list_recent_deploys)
    return mcp
