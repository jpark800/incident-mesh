import asyncio

import pytest
from langchain_core.tools import StructuredTool, ToolException
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from incimesh.adapters.mcp_tools import load_tools
from incimesh.core.tools import ToolRegistry, bare_name, model_name


def named(name: str) -> StructuredTool:
    return StructuredTool.from_function(lambda: "", name=name, description=name)


def test_the_registry_classifies_tools_by_bare_name():
    registry = ToolRegistry()

    assert registry.kind("alertmanager.query_metrics") == "read_only"
    assert registry.kind("search_runbooks") == "read_only"
    assert registry.kind("toy-service.rollback_deploy") == "mutating"
    assert registry.kind("close_incident") == "mutating"


def test_an_unclassified_tool_is_treated_as_mutating():
    registry = ToolRegistry()
    tools = [named("toy-service.restart"), named("alertmanager.query_logs")]

    assert registry.kind("toy-service.restart") == "mutating"
    assert [t.name for t in registry.read_only(tools)] == ["alertmanager.query_logs"]
    assert [t.name for t in registry.mutating(tools)] == ["toy-service.restart"]


def test_models_see_names_without_dots():
    assert bare_name("legacy-monitor.query_metrics") == "query_metrics"
    assert model_name("legacy-monitor.query_metrics") == "legacy-monitor__query_metrics"


def test_mcp_tools_are_namespaced_and_report_errors():
    server = MCPServer("demo")

    def echo(text: str) -> str:
        """Echo the text."""
        if text == "boom":
            raise ToolError("no booms")
        return text

    server.add_tool(echo)

    [tool] = load_tools("demo-source", server)

    assert (tool.name, tool.description) == ("demo-source.echo", "Echo the text.")
    assert tool.invoke({"text": "hi"}) == "hi"
    with pytest.raises(ToolException, match="no booms"):
        tool.invoke({"text": "boom"})


def test_mcp_tools_load_and_run_inside_a_running_event_loop():
    server = MCPServer("demo")

    def echo(text: str) -> str:
        """Echo the text."""
        return text

    server.add_tool(echo)

    async def inside_a_loop() -> str:
        [tool] = load_tools("demo-source", server)
        return tool.invoke({"text": "hi"})

    assert asyncio.run(inside_a_loop()) == "hi"
