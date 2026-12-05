"""CloudWatch alarms as an alert source (#134).

- **Intake:** each alarm sends its state changes to an SNS topic, which invokes the alarms Lambda
  with the alarm's notification. ALARM is firing and OK is resolved; INSUFFICIENT_DATA is left out.
  The alarm's ARN identifies the alert, its `Service` dimension names the service, and its state
  reason is the alert's text.
- **Actions:** CloudWatch can't acknowledge, resolve or annotate an alarm, and an alarm clears when
  its metric recovers. Silence and unsilence disable and enable the alarm's actions, so it stops or
  starts notifying.
- **Firing a scenario's alert:** alarms are named `<alarm prefix><service>-<metric>`, and launching
  a scenario sets its alarm to ALARM, with the alert's text as the reason, so the alert goes the
  real way: alarm, SNS, intake. With `settle`, it first waits, with the alarm's actions off, until
  the service plays the new scenario and the alarm sees only its data (#147).
"""

import time
from collections.abc import Callable, Mapping
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

from incimesh.core.models import AlertAction, AlertActionResult, AlertEvent, SourceAction, utc_now
from incimesh.core.scenario import ScenarioAlert
from incimesh.sources import METRIC_ALERT_TYPES
from incimesh.sources.sim_system import SimSystem

if TYPE_CHECKING:
    from types_boto3_cloudwatch.client import CloudWatchClient

STATES = {"ALARM": "firing", "OK": "resolved"}


class CloudWatchSource:
    capabilities: frozenset[SourceAction] = frozenset({"silence", "unsilence"})

    def __init__(
        self,
        source_id: str,
        ledger: SimSystem,
        client: "CloudWatchClient",
        alarm_prefix: str,
        approve_silence: Callable[[AlertAction], bool],
        clock: Callable[[], datetime] = utc_now,
        settle: timedelta = timedelta(0),
        sleep: Callable[[float], None] = time.sleep,
    ):
        self.source_id = source_id
        self.ledger = ledger
        """Which actions were applied, kept as the simulated sources keep theirs, so each is
        applied once and never out of order."""
        self.client = client
        self.alarm_prefix = alarm_prefix
        self.approve_silence = approve_silence
        self.clock = clock
        self.settle = settle
        """How long a new scenario's data takes to fill the alarm's latest periods (#147)."""
        self.sleep = sleep

    def alarm_name(self, service: str, metric: str) -> str:
        return f"{self.alarm_prefix}{service}-{metric}"

    def fire(self, alert: ScenarioAlert, service: str, at: datetime) -> None:
        """Set the scenario's alarm to ALARM, so it notifies once.

        The alarm is set to OK first, with its actions off so that sends nothing, so this change
        notifies even if it was still in ALARM. Then, with `settle`, it waits with the actions
        still off: the earlier scenario's healthy data could otherwise set the alarm back to OK
        moments after it fires (#147). The new data may set it to ALARM meanwhile, silently, so it
        is set to OK again before its actions go back on."""
        if alert.metric is None:
            raise ValueError("a CloudWatch alert names a metric")
        name = self.alarm_name(service, alert.metric)
        reason = alert.summary or f"{service} {alert.metric} above {alert.threshold}"
        self.client.disable_alarm_actions(AlarmNames=[name])
        self.client.set_alarm_state(
            AlarmName=name, StateValue="OK", StateReason="Reset for a new scenario"
        )
        if self.settle:
            self.sleep(self.settle.total_seconds())
            self.client.set_alarm_state(
                AlarmName=name, StateValue="OK", StateReason="Reset for a new scenario"
            )
        self.client.enable_alarm_actions(AlarmNames=[name])
        self.client.set_alarm_state(AlarmName=name, StateValue="ALARM", StateReason=reason)

    def to_events(self, payload: Mapping[str, Any]) -> list[AlertEvent]:
        """The alarm notification's state change, unless it is to INSUFFICIENT_DATA."""
        status = STATES.get(payload["NewStateValue"])
        if status is None:
            return []
        trigger: Mapping[str, Any] = payload["Trigger"]
        dimensions = {d["name"]: d["value"] for d in trigger.get("Dimensions", [])}
        metric: str = trigger["MetricName"]
        return [
            AlertEvent.model_validate(
                {
                    "source": self.source_id,
                    "source_alert_id": payload.get("AlarmArn") or payload["AlarmName"],
                    "status": status,
                    "service": dimensions["Service"],
                    "alert_type": METRIC_ALERT_TYPES.get(metric, "error_rate"),
                    "summary": payload["NewStateReason"],
                    "fired_at": datetime.strptime(
                        payload["StateChangeTime"], "%Y-%m-%dT%H:%M:%S.%f%z"
                    ),
                    "metric": metric,
                    "threshold": trigger["Threshold"],
                }
            )
        ]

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
        """Turn the alarm's actions off or on, once the ledger has checked the action is new. A
        silence needs its approval; without it, nothing changes."""
        if action.action == "silence" and not self.approve_silence(action):
            return False
        name = action.source_alert_id.rsplit(":alarm:", 1)[-1]
        if action.action == "silence":
            self.client.disable_alarm_actions(AlarmNames=[name])
        else:
            self.client.enable_alarm_actions(AlarmNames=[name])
        return True
