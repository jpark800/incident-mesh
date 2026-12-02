"""A simulated Alertmanager-style source.

Its webhook groups alerts identified by fingerprint. It supports silences with an expiry, and it
can't acknowledge or resolve: an alert clears when its rule stops firing.
"""

import hashlib
from collections.abc import Mapping
from datetime import datetime
from typing import Any

from incimesh.core.models import AlertEvent, AlertStatus, AlertType, SourceAction
from incimesh.core.scenario import ScenarioAlert
from incimesh.sources.sim_system import SimSource

METRIC_ALERT_TYPES: dict[str, AlertType] = {
    "error_rate": "error_rate",
    "latency_p99": "latency",
    "throttles": "saturation",
    "concurrent_executions": "saturation",
}


class SimAlertmanager(SimSource):
    capabilities: frozenset[SourceAction] = frozenset({"silence", "unsilence"})

    def fire(
        self, alert: ScenarioAlert, service: str, at: datetime, status: AlertStatus = "firing"
    ) -> dict[str, Any]:
        """The webhook this system sends when the scenario's alert changes state."""
        if alert.metric is None:
            raise ValueError("an Alertmanager-style alert names a metric")
        name = f"{service}-{alert.metric}"
        fingerprint = hashlib.sha256(f"{self.source_id}/{name}".encode()).hexdigest()[:16]
        if status == "firing":
            self.system.remember(fingerprint, {"name": name, "starts_at": at.isoformat()})
        starts_at = self.system.alert(fingerprint).get("starts_at", at.isoformat())
        return {
            "version": "4",
            "status": status,
            "alerts": [
                {
                    "status": status,
                    "fingerprint": fingerprint,
                    "labels": {
                        "alertname": name,
                        "service": service,
                        "alert_type": METRIC_ALERT_TYPES[alert.metric],
                        "metric": alert.metric,
                    },
                    "annotations": {
                        "summary": alert.summary
                        or f"{service} {alert.metric} above {alert.threshold}",
                        "threshold": alert.threshold,
                    },
                    "startsAt": starts_at,
                    "endsAt": at.isoformat() if status == "resolved" else None,
                }
            ],
        }

    def to_events(self, payload: Mapping[str, Any]) -> list[AlertEvent]:
        return [
            AlertEvent.model_validate(
                {
                    "source": self.source_id,
                    "source_alert_id": alert["fingerprint"],
                    "status": alert["status"],
                    "service": alert["labels"]["service"],
                    "alert_type": alert["labels"]["alert_type"],
                    "summary": alert["annotations"]["summary"],
                    "fired_at": alert["endsAt"] or alert["startsAt"],
                    "metric": alert["labels"]["metric"],
                    "threshold": alert["annotations"]["threshold"],
                }
            )
            for alert in payload["alerts"]
        ]
