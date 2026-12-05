"""MCP tools as LangChain tools, namespaced by the source they serve: `<source>.<tool>`.

A server can be an in-process MCPServer, as locally, a URL, or a `Connector` that opens a new
transport, as for AgentCore Gateway (#138). Each call opens its own MCP session, so the tools can
be called from any thread.
"""

import asyncio
from collections.abc import Awaitable, Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any, cast

import anyio
from langchain_core.tools import BaseTool, StructuredTool, ToolException
from mcp import Client
from mcp.client._transport import Transport
from mcp.server.lowlevel import Server as LowLevelServer
from mcp.server.mcpserver import MCPServer
from mcp.shared.exceptions import MCPError
from mcp.types import CallToolResult, TextContent, Tool


@dataclass(frozen=True)
class Connector:
    """Opens a new transport for each MCP client, such as a signed one to AgentCore Gateway."""

    open: Callable[[], Transport]


Server = MCPServer[Any] | LowLevelServer[Any] | str | Connector


def client(server: Server) -> Client:
    return Client(server.open() if isinstance(server, Connector) else server)


def blocking[T](work: Callable[[], Awaitable[T]]) -> T:
    """Run async MCP client code from sync code. A thread whose event loop is already running,
    such as uvicorn's while it builds the app, can't start another, so that work gets its own."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return anyio.run(work)
    with ThreadPoolExecutor(1) as thread:
        return thread.submit(anyio.run, work).result()


def load_tools(namespace: str, server: Server) -> list[BaseTool]:
    return named_tools(server, lambda name: f"{namespace}.{name}")


def list_tools(server: Server) -> list[Tool]:
    async def listing() -> list[Tool]:
        async with client(server) as session:
            return (await session.list_tools()).tools

    return blocking(listing)


def named_tools(server: Server, rename: Callable[[str], str | None]) -> list[BaseTool]:
    """The server's tools, each named as `rename` says; it leaves out those it gives no name."""
    return [
        StructuredTool(
            name=name,
            description=tool.description or "",
            args_schema=tool.input_schema,
            func=caller(server, tool.name),
        )
        for tool in list_tools(server)
        if (name := rename(tool.name)) is not None
    ]


def protocol_error(error: BaseException) -> MCPError | None:
    """The MCP error inside the client's exception group, if that is what failed."""
    if isinstance(error, MCPError):
        return error
    if isinstance(error, BaseExceptionGroup):
        group = cast(BaseExceptionGroup[BaseException], error)
        for inner in group.exceptions:
            found = protocol_error(inner)
            if found is not None:
                return found
    return None


def caller(server: Server, name: str) -> Callable[..., str]:
    """Calls the tool. A failed call raises ToolException with the server's message, whether the
    tool reported it or the server refused the call, as AgentCore Policy does (#139)."""

    def call(**args: Any) -> str:
        async def request() -> CallToolResult:
            async with client(server) as session:
                return await session.call_tool(name, args)

        try:
            result = blocking(request)
        except Exception as error:
            refused = protocol_error(error)
            if refused is None:
                raise
            raise ToolException(refused.message) from error
        text = "\n".join(part.text for part in result.content if isinstance(part, TextContent))
        if result.is_error:
            raise ToolException(text)
        return text

    return call
