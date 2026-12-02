"""Local MCP servers: metrics, logs, deploys and actions.

Each module builds a server around a backend, such as the local simulator. The core reaches them
only through MCP, namespaced by the source they serve, so it can't tell them from remote ones.
"""

from collections.abc import Callable

from mcp.server.mcpserver.exceptions import ToolError


def reported[**P, T](call: Callable[P, T], *args: P.args, **kwargs: P.kwargs) -> T:
    """Call the backend, returning a lookup failure to the client as a tool error."""
    try:
        return call(*args, **kwargs)
    except LookupError as error:
        raise ToolError(str(error)) from error
