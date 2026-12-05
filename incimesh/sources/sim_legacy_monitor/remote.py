"""The simulated legacy monitor on AWS, reached through its API (#140).

The monitor runs on a Lambda of its own (`incimesh.demo.legacy_monitor`), outside IncidentMesh, and
sends its own webhook. This is IncidentMesh's side of it:

- **Firing a scenario's alert:** sets the check to CRITICAL through the monitor's API, as
  CloudWatch's `SetAlarmState` does for an alarm; the monitor then sends its webhook to intake.
- **Intake:** the same webhook format as the local monitor's, with a link to the check's page.
- **Actions:** every action, through the API, with the monitor's API key. As for CloudWatch, a
  ledger in IncidentMesh's simulator table applies each action once and in order, and a silence
  needs its approval before the monitor is asked.

The monitor's address and the name of its key's SSM parameter come from the demo environment.
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import httpx

from incimesh.core.models import AlertAction, AlertActionResult, AlertEvent, SourceAction, utc_now
from incimesh.core.scenario import ScenarioAlert
from incimesh.sources.sim_legacy_monitor import check_events
from incimesh.sources.sim_system import SimSystem


@dataclass(frozen=True)
class Endpoint:
    """Where the monitor's API is, and its key."""

    url: str
    key: str


class MonitorUnavailable(RuntimeError):
    """The demo environment, and the monitor with it, is down."""


class LegacyMonitorApi:
    capabilities: frozenset[SourceAction] = frozenset(
        {"acknowledge", "resolve", "silence", "unsilence", "annotate"}
    )

    def __init__(
        self,
        source_id: str,
        ledger: SimSystem,
        endpoint: Callable[[], Endpoint | None],
        approve_silence: Callable[[AlertAction], bool],
        clock: Callable[[], datetime] = utc_now,
        http: httpx.Client | None = None,
    ):
        self.source_id = source_id
        self.ledger = ledger
        self.endpoint = endpoint
        self.approve_silence = approve_silence
        self.clock = clock
        self.http = http or httpx.Client(timeout=60)

    def _post(self, path: str, body: Mapping[str, Any]) -> dict[str, Any]:
        endpoint = self.endpoint()
        if endpoint is None:
            raise MonitorUnavailable("the legacy monitor is down with the demo environment")
        response = self.http.post(
            f"{endpoint.url.rstrip('/')}{path}",
            json=body,
            headers={"Authorization": f"Bearer {endpoint.key}"},
        )
        response.raise_for_status()
        return response.json()

    def fire(self, alert: ScenarioAlert, service: str, at: datetime) -> None:
        """Set the scenario's check to CRITICAL. The monitor notifies intake itself."""
        if alert.check is None:
            raise ValueError("a legacy monitor alert names a check")
        message = alert.summary or f"{alert.check} is failing"
        self._post(
            f"/api/checks/chk-{alert.check}/state",
            {
                "check": alert.check,
                "service": service,
                "state": "CRITICAL",
                "message": message,
                "at": at.isoformat(),
            },
        )

    def to_events(self, payload: Mapping[str, Any]) -> list[AlertEvent]:
        return check_events(self.source_id, payload)

    def apply(self, action: AlertAction) -> AlertActionResult:
        if action.action not in self.capabilities:
            status, detail = "not_supported", None
        else:
            status, detail = self.ledger.apply(action, self._change)
        return AlertActionResult(
            action_id=action.action_id,
            incident_id=action.incident_id,
            source=self.source_id,
            source_alert_id=action.source_alert_id,
            status=status,
            detail=detail,
            at=self.clock(),
        )

    def _change(self, action: AlertAction) -> bool:
        """Ask the monitor to apply the action, once the ledger has checked it is new. A silence
        needs its approval; without it, the monitor isn't asked."""
        if action.action == "silence" and not self.approve_silence(action):
            return False
        answer = self._post(
            f"/api/checks/{action.source_alert_id}/actions",
            action.model_dump(mode="json", include={"action_id", "sequence", "action", "note"})
            | {"silence_until": action.silence_until.isoformat() if action.silence_until else None},
        )
        if answer.get("status") != "applied":
            raise RuntimeError(f"the legacy monitor didn't apply {action.action_id}: {answer}")
        return True
