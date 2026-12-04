"""The simulator's state and the simulated systems' state on AWS, in a DynamoDB table of their own:
they stand in for systems outside IncidentMesh.

| Item | pk | sk |
| :--- | :--- | :--- |
| A service's simulator state | `service#<service>` | `state` |
| A simulated alert | `sim#<source>` | `alert#<alert ID>` |
| An applied action | `sim#<source>` | `applied-id#<action ID>` |
| The order actions were applied in | `sim#<source>` | `applied#<time in ns>#<action ID>` |
"""

import json
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from incimesh.adapters.aws.dynamodb import Table, item, key, number, text
from incimesh.core.models import AlertAction
from incimesh.sources.sim_system import Outcome, apply_effect

if TYPE_CHECKING:
    from incimesh.adapters.aws.dynamodb import Write


class DynamoServiceStates:
    """The simulator's state for each service, in the simulator's table."""

    def __init__(self, table: Table):
        self.table = table

    def load(self, service: str) -> str | None:
        item = self.table.get(f"service#{service}", "state")
        return None if item is None else text(item, "data")

    def save(self, service: str, state: str) -> None:
        self.table.client.put_item(
            TableName=self.table.name,
            Item=item(f"service#{service}", "state", data={"S": state}),
        )


class DynamoSimSystem:
    """One simulated system's alerts and applied actions, in the simulator's table. Each alert
    item carries a revision, so concurrent changes to it are written one at a time."""

    def __init__(self, table: Table, source_id: str):
        self.table = table
        self.pk = f"sim#{source_id}"

    def remember(self, alert_id: str, details: dict[str, Any]) -> None:
        while True:
            state, last, revision = self._alert(alert_id)
            if self.table.transact([self._save(alert_id, state | details, last, revision)]):
                return

    def alert(self, alert_id: str) -> dict[str, Any]:
        return self._alert(alert_id)[0]

    def apply(self, action: AlertAction, allowed: Callable[[AlertAction], bool]) -> Outcome:
        allows: bool | None = None
        while True:
            if self.table.get(self.pk, f"applied-id#{action.action_id}") is not None:
                return "applied", "already applied"
            state, last, revision = self._alert(action.source_alert_id)
            if action.sequence <= last:
                return "skipped", f"sequence {action.sequence} is not newer than {last}"
            if allows is None:
                allows = allowed(action)
            if not allows:
                return "failed", "the approval check failed"
            effect = apply_effect(state, action)
            applied = key(self.pk, f"applied-id#{action.action_id}")
            order = f"applied#{self.table.sequence()}#{action.action_id}"
            if self.table.transact(
                [
                    self._save(action.source_alert_id, effect, action.sequence, revision),
                    self.table.put(applied, "attribute_not_exists(pk)"),
                    self.table.put(item(self.pk, order, action_id={"S": action.action_id})),
                ]
            ):
                return "applied", None

    def applied(self) -> list[str]:
        return [text(found, "action_id") for found in self.table.query(self.pk, prefix="applied#")]

    def _alert(self, alert_id: str) -> tuple[dict[str, Any], int, int]:
        found = self.table.get(self.pk, f"alert#{alert_id}")
        if found is None:
            return {}, 0, 0
        return json.loads(text(found, "state")), number(found, "last"), number(found, "revision")

    def _save(self, alert_id: str, state: dict[str, Any], last: int, revision: int) -> "Write":
        alert = item(
            self.pk,
            f"alert#{alert_id}",
            state={"S": json.dumps(state)},
            last={"N": str(last)},
            revision={"N": str(revision + 1)},
        )
        if revision == 0:
            return self.table.put(alert, "attribute_not_exists(pk)")
        return self.table.put(alert, "revision = :revision", {":revision": {"N": str(revision)}})
