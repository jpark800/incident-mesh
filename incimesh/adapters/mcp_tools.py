"""MCP tools as LangChain tools, namespaced by the source they serve: `<source>.<tool>`.

A server can be an in-process MCPServer, as locally, or a URL. Each call opens its own MCP
session, so the tools can be called from any thread.
"""

import asyncio
from collections.abc import Awaitable, Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import anyio
from langchain_core.tools import BaseTool, StructuredTool, ToolException
from mcp import Client
from mcp.server.mcpserver import MCPServer
from mcp.types import CallToolResult, TextContent, Tool

Server = MCPServer | str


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
    async def listing() -> list[Tool]:
        async with Client(server) as client:
            return (await client.list_tools()).tools

    return [
        StructuredTool(
            name=f"{namespace}.{tool.name}",
            description=tool.description or "",
            args_schema=tool.input_schema,
            func=caller(server, tool.name),
        )
        for tool in blocking(listing)
    ]


def caller(server: Server, name: str) -> Callable[..., str]:
    def call(**args: Any) -> str:
        async def request() -> CallToolResult:
            async with Client(server) as client:
                return await client.call_tool(name, args)

        result = blocking(request)
        text = "\n".join(part.text for part in result.content if isinstance(part, TextContent))
        if result.is_error:
            raise ToolException(text)
        return text

    return call
