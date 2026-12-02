"""Mutating tools. Each checks the approval it is given before acting, whoever calls it."""

from collections.abc import Callable
from typing import Protocol

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from incimesh.core.models import ParamValue, ProposedAction
from incimesh.mcp_servers import reported

ApprovalCheck = Callable[[str, ProposedAction, str], bool]
"""Uses up the approval if it allows the action on the incident: (incident, action, approval)."""


class ActionsBackend(Protocol):
    def rollback(self, service: str, to_version: str) -> str: ...

    def toggle_flag(self, service: str, flag: str, enabled: bool) -> str: ...

    def set_concurrency(self, service: str, limit: int) -> str: ...


def server(backend: ActionsBackend, check: ApprovalCheck) -> MCPServer:
    def gate(incident_id: str, approval_id: str, action: ProposedAction) -> None:
        if not check(incident_id, action, approval_id):
            raise ToolError(f"approval {approval_id} doesn't allow this {action.name}")

    def rollback_deploy(incident_id: str, approval_id: str, service: str, to_version: str) -> str:
        """Roll the service back to an earlier version. Needs an approval for exactly this."""
        params: dict[str, ParamValue] = {"service": service, "to_version": to_version}
        gate(incident_id, approval_id, ProposedAction(name="rollback_deploy", params=params))
        return reported(backend.rollback, service, to_version)

    def toggle_feature_flag(
        incident_id: str, approval_id: str, service: str, flag: str, enabled: bool
    ) -> str:
        """Turn a feature flag on or off. Needs an approval for exactly this."""
        params: dict[str, ParamValue] = {"service": service, "flag": flag, "enabled": enabled}
        gate(incident_id, approval_id, ProposedAction(name="toggle_feature_flag", params=params))
        return reported(backend.toggle_flag, service, flag, enabled)

    def set_concurrency(incident_id: str, approval_id: str, service: str, limit: int) -> str:
        """Limit the service's concurrency. Needs an approval for exactly this."""
        params: dict[str, ParamValue] = {"service": service, "limit": limit}
        gate(incident_id, approval_id, ProposedAction(name="set_concurrency", params=params))
        return reported(backend.set_concurrency, service, limit)

    mcp = MCPServer("actions")
    for tool in (rollback_deploy, toggle_feature_flag, set_concurrency):
        mcp.add_tool(tool)
    return mcp
