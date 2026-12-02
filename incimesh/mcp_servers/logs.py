import json
from collections import Counter
from typing import Any, Protocol

from mcp.server.mcpserver import MCPServer

from incimesh.mcp_servers import reported

COUNTED = ("version", "error_type", "dependency", "event")


class LogsBackend(Protocol):
    def logs(self, service: str) -> list[dict[str, Any]]: ...


def server(backend: LogsBackend) -> MCPServer:
    def query_logs(
        service: str,
        errors_only: bool = False,
        version: str | None = None,
        contains: str | None = None,
        min_latency_ms: int | None = None,
        limit: int = 20,
    ) -> str:
        """A service's request logs. Counts every matching line by version, flag, error type,
        dependency and event, gives the first and last times, and returns up to `limit` of the
        earliest matching lines. `errors_only` keeps lines with status 500 or above, and
        `min_latency_ms` keeps requests at least that slow."""
        lines = reported(backend.logs, service)
        matched = [
            line
            for line in lines
            if (not errors_only or line.get("status", 0) >= 500)
            and (min_latency_ms is None or line.get("latency_ms", 0) >= min_latency_ms)
            and (version is None or line.get("version") == version)
            and (contains is None or contains.lower() in json.dumps(line).lower())
        ]
        counts = {
            field: Counter(str(line[field]) for line in matched if field in line)
            for field in COUNTED
        }
        counts["flags"] = Counter(flag for line in matched for flag in line.get("flags", []))
        return json.dumps(
            {
                "service": service,
                "matched": len(matched),
                "of": len(lines),
                "first_at": matched[0]["ts"] if matched else None,
                "last_at": matched[-1]["ts"] if matched else None,
                "counts": {field: dict(count) for field, count in counts.items() if count},
                "lines": matched[:limit],
            }
        )

    mcp = MCPServer("logs")
    mcp.add_tool(query_logs)
    return mcp
