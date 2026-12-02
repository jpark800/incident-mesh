"""The tool registry: which tools are read-only and which mutate, and the names models see.

Tools reach the core as LangChain tools, named `<source>.<tool>`. Only read-only tools are ever
bound to the model; an unclassified tool is treated as mutating.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Literal

from langchain_core.tools import BaseTool

ToolKind = Literal["read_only", "mutating"]

DEFAULT_KINDS: dict[str, ToolKind] = {
    "query_metrics": "read_only",
    "query_logs": "read_only",
    "list_recent_deploys": "read_only",
    "search_runbooks": "read_only",
    "search_incidents": "read_only",
    "rollback_deploy": "mutating",
    "toggle_feature_flag": "mutating",
    "set_concurrency": "mutating",
    "close_incident": "mutating",
}


def bare_name(name: str) -> str:
    """The tool's name without its source namespace."""
    return name.rsplit(".", 1)[-1]


def model_name(name: str) -> str:
    """The name a model sees. Model APIs don't accept dots in tool names."""
    return name.replace(".", "__")


@dataclass(frozen=True)
class ToolRegistry:
    kinds: Mapping[str, ToolKind] = field(default_factory=lambda: dict(DEFAULT_KINDS))

    def kind(self, name: str) -> ToolKind:
        return self.kinds.get(bare_name(name), "mutating")

    def read_only(self, tools: Sequence[BaseTool]) -> list[BaseTool]:
        return [tool for tool in tools if self.kind(tool.name) == "read_only"]

    def mutating(self, tools: Sequence[BaseTool]) -> list[BaseTool]:
        return [tool for tool in tools if self.kind(tool.name) == "mutating"]
