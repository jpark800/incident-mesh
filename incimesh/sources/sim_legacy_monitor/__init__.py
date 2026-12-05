"""A simulated legacy monitor: one webhook per check, and an API that supports every action.

After it resolves a check because IncidentMesh asked it to, it sends an OK notification back,
which intake recognizes as an echo. Locally it runs in IncidentMesh's process. On AWS it is a
Lambda of its own (`incimesh.demo.legacy_monitor`), which `remote.LegacyMonitorApi` reaches
through its API (#140); both send the same webhook.
"""

from collections.abc import Callable, Mapping
from datetime import datetime
from typing import Any

from incimesh.core.models import (
    AlertAction,
    AlertActionResult,
    AlertEvent,
    AlertStatus,
    SourceAction,
)
from incimesh.core.scenario import ScenarioAlert
from incimesh.sources.sim_system import SimSource

CHECK_KINDS = {"http-5xx": "error_rate", "latency-p99": "latency"}


def check_events(source_id: str, payload: Mapping[str, Any]) -> list[AlertEvent]:
    """The monitor's webhook as an alert. On AWS it links to the check's status page."""
    kind = next(kind for suffix, kind in CHECK_KINDS.items() if payload["check"].endswith(suffix))
    return [
        AlertEvent.model_validate(
            {
                "source": source_id,
                "source_alert_id": payload["check_id"],
                "status": "firing" if payload["state"] == "CRITICAL" else "resolved",
                "service": payload["service"],
                "alert_type": kind,
                "summary": payload["message"],
                "fired_at": payload["at"],
                "url": payload.get("url"),
            }
        )
    ]


class SimLegacyMonitor(SimSource):
    capabilities: frozenset[SourceAction] = frozenset(
        {"acknowledge", "resolve", "silence", "unsilence", "annotate"}
    )
    on_notify: Callable[[Mapping[str, Any]], None] | None = None
    """Where the monitor's notifications go. The composition root points it at intake."""

    def fire(
        self, alert: ScenarioAlert, service: str, at: datetime, status: AlertStatus = "firing"
    ) -> dict[str, Any]:
        """The webhook this system sends when the scenario's check changes state."""
        if alert.check is None:
            raise ValueError("a legacy monitor alert names a check")
        check_id = f"chk-{alert.check}"
        self.system.remember(check_id, {"check": alert.check, "service": service})
        notification = self._notification(check_id, alert.check, service, status, at)
        if alert.summary and status == "firing":
            notification["message"] = alert.summary
        return notification

    def to_events(self, payload: Mapping[str, Any]) -> list[AlertEvent]:
        return check_events(self.source_id, payload)

    def apply(self, action: AlertAction) -> AlertActionResult:
        result = super().apply(action)
        check = self.system.alert(action.source_alert_id)
        newly_resolved = (
            action.action == "resolve" and result.status == "applied" and not result.detail
        )
        if newly_resolved and self.on_notify and "check" in check:
            self.on_notify(
                self._notification(
                    action.source_alert_id,
                    check["check"],
                    check["service"],
                    "resolved",
                    self.clock(),
                )
            )
        return result

    @staticmethod
    def _notification(
        check_id: str, check: str, service: str, status: AlertStatus, at: datetime
    ) -> dict[str, Any]:
        state, verb = ("CRITICAL", "failing") if status == "firing" else ("OK", "passing")
        return {
            "check_id": check_id,
            "check": check,
            "service": service,
            "state": state,
            "message": f"{check} is {verb}",
            "at": at.isoformat(),
        }
