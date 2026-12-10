"""The event log, incidents, approvals, outbox and settings in one DynamoDB table.

Every item has a string partition key `pk` and sort key `sk`. Lists are kept as small index items
under one partition key, sorted by their sort key, rather than in secondary indexes, so every read
is strongly consistent:

| Item | pk | sk |
| :--- | :--- | :--- |
| Incident | `incident#<id>` | `incident` |
| Event | `incident#<id>` | `event#<time in ns>#<event ID>` |
| Every incident, by opening time | `incidents` | `<opened at>#<id>` |
| A service's incidents | `service#<service>` | `<opened at>#<id>` |
| The incidents grouping an alert | `alert#<source>#<alert ID>` | `<opened at>#<id>` |
| An alert seen at intake | `seen#<source>#<alert ID>` | `<status>#<fired at>` |
| Outbox action | `action#<action ID>` | `action` |
| Pending outbox action | `outbox` | `<time in ns>#<action ID>` |
| Approval | `approval#<id>` | `approval` |
| Settings | `settings` | `settings` |
| A day's launches, in all and by person (#143) | `launches#<day>` | `total`, or `person#<email>` |

The table's stream carries each new pending outbox item to the action adapters: an EventBridge
Pipe passes on inserts with `pk = outbox`. Events are ordered by the time they were written, which
the processes on AWS keep in step through Amazon Time Sync.
"""

import random
import threading
import time
from collections.abc import Iterator, Sequence
from datetime import UTC, date, datetime
from typing import TYPE_CHECKING

from botocore.exceptions import ClientError

from incimesh.core.models import (
    ACTIVE_STATES,
    AlertAction,
    AlertEvent,
    Approval,
    Incident,
    IncidentEvent,
    Settings,
)
from incimesh.core.ports import ConflictError, LaunchLimit

if TYPE_CHECKING:
    from types_boto3_dynamodb.client import DynamoDBClient
    from types_boto3_dynamodb.type_defs import (
        AttributeValueTypeDef,
        PutTypeDef,
        QueryInputTypeDef,
        TransactWriteItemTypeDef,
        UpdateTypeDef,
    )

    Item = dict[str, AttributeValueTypeDef]
    Write = TransactWriteItemTypeDef


def sortable(at: datetime) -> str:
    """A UTC time whose text sorts in time order."""
    return at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def key(pk: str, sk: str) -> "Item":
    return {"pk": {"S": pk}, "sk": {"S": sk}}


def item(pk: str, sk: str, **attributes: "AttributeValueTypeDef") -> "Item":
    return {"pk": {"S": pk}, "sk": {"S": sk}, **attributes}


def text(item: "Item", name: str) -> str:
    return item[name].get("S", "")


def number(item: "Item", name: str) -> int:
    return int(item[name].get("N", "0"))


class Table:
    """One DynamoDB table, read with strong consistency."""

    def __init__(self, client: "DynamoDBClient", name: str):
        self.client = client
        self.name = name
        self.lock = threading.Lock()
        self.last_ns = 0

    def sequence(self) -> str:
        """A time in nanoseconds, increasing within this process, for ordering items."""
        with self.lock:
            self.last_ns = max(time.time_ns(), self.last_ns + 1)
            return f"{self.last_ns:020d}"

    def get(self, pk: str, sk: str) -> "Item | None":
        found = self.client.get_item(TableName=self.name, Key=key(pk, sk), ConsistentRead=True)
        return found.get("Item")

    def query(
        self, pk: str, prefix: str = "", since: str | None = None, newest_first: bool = False
    ) -> Iterator["Item"]:
        """The partition's items in sort key order: those whose sort key starts with `prefix`, or
        with `since`, those whose sort key is at least `since`."""
        values: Item = {":pk": {"S": pk}}
        condition = "pk = :pk"
        if since is not None:
            condition += " AND sk >= :since"
            values[":since"] = {"S": since}
        elif prefix:
            condition += " AND begins_with(sk, :prefix)"
            values[":prefix"] = {"S": prefix}
        request: QueryInputTypeDef = {
            "TableName": self.name,
            "KeyConditionExpression": condition,
            "ExpressionAttributeValues": values,
            "ConsistentRead": True,
            "ScanIndexForward": not newest_first,
        }
        while True:
            page = self.client.query(**request)
            yield from page["Items"]
            if "LastEvaluatedKey" not in page:
                return
            request["ExclusiveStartKey"] = page["LastEvaluatedKey"]

    def transact(self, writes: Sequence["Write"]) -> bool:
        """Write the items together. False, writing nothing, if the first one's condition failed."""
        try:
            self.client.transact_write_items(TransactItems=list(writes))
        except ClientError as error:
            reasons = error.response.get("CancellationReasons", [])
            if reasons and reasons[0].get("Code") == "ConditionalCheckFailed":
                return False
            raise
        return True

    def put(
        self, item: "Item", condition: str | None = None, values: "Item | None" = None
    ) -> "Write":
        """A write of the item, if the condition holds."""
        put: PutTypeDef = {"TableName": self.name, "Item": item}
        if condition is not None:
            put["ConditionExpression"] = condition
        if values:
            put["ExpressionAttributeValues"] = values
        return {"Put": put}


class DynamoEventStore:
    def __init__(self, table: Table):
        self.table = table

    def create_incident(self, incident: Incident, events: Sequence[IncidentEvent]) -> None:
        opened = f"{sortable(incident.opened_at)}#{incident.id}"
        writes = [
            self.table.put(self._incident(incident), "attribute_not_exists(pk)"),
            self.table.put(item("incidents", opened, id={"S": incident.id})),
            self.table.put(item(f"service#{incident.service}", opened, id={"S": incident.id})),
            *self._links(incident),
            *self._events(events),
        ]
        if not self.table.transact(writes):
            raise ConflictError(f"incident {incident.id} already exists")

    def get_incident(self, incident_id: str) -> Incident | None:
        item = self.table.get(f"incident#{incident_id}", "incident")
        return (
            None
            if item is None
            else Incident.model_validate_json(text(item, "data"), extra="ignore")
        )

    def list_incidents(self, limit: int = 50) -> list[Incident]:
        found: list[Incident] = []
        for item in self.table.query("incidents", newest_first=True):
            if len(found) == limit:
                break
            incident = self.get_incident(text(item, "id"))
            if incident is not None:
                found.append(incident)
        return found

    def find_open_incident(self, service: str, since: datetime) -> Incident | None:
        for item in self.table.query(
            f"service#{service}", since=sortable(since), newest_first=True
        ):
            incident = self.get_incident(text(item, "id"))
            if incident is not None and incident.state in ACTIVE_STATES:
                return incident
        return None

    def find_incident_for_alert(self, source: str, source_alert_id: str) -> Incident | None:
        for item in self.table.query(f"alert#{source}#{source_alert_id}", newest_first=True):
            return self.get_incident(text(item, "id"))
        return None

    def record_alert(self, alert: AlertEvent) -> bool:
        seen = key(
            f"seen#{alert.source}#{alert.source_alert_id}",
            f"{alert.status}#{sortable(alert.fired_at)}",
        )
        return self.table.transact([self.table.put(seen, "attribute_not_exists(pk)")])

    def update_incident(
        self,
        incident: Incident,
        events: Sequence[IncidentEvent] = (),
        actions: Sequence[AlertAction] = (),
    ) -> Incident:
        saved = incident.model_copy(update={"version": incident.version + 1})
        writes: list[Write] = [
            {
                "Update": {
                    "TableName": self.table.name,
                    "Key": key(f"incident#{incident.id}", "incident"),
                    "UpdateExpression": "SET #data = :data, version = :new",
                    "ConditionExpression": "version = :old",
                    "ExpressionAttributeNames": {"#data": "data"},
                    "ExpressionAttributeValues": {
                        ":data": {"S": saved.model_dump_json()},
                        ":new": {"N": str(saved.version)},
                        ":old": {"N": str(incident.version)},
                    },
                }
            },
            *self._links(saved),
            *self._events(events),
        ]
        for action in actions:
            queued = f"{self.table.sequence()}#{action.action_id}"
            data: AttributeValueTypeDef = {"S": action.model_dump_json()}
            writes.append(
                self.table.put(
                    item(f"action#{action.action_id}", "action", data=data, queued={"S": queued})
                )
            )
            writes.append(
                self.table.put(item("outbox", queued, data=data, source={"S": action.source}))
            )
        if not self.table.transact(writes):
            raise ConflictError(f"incident {incident.id} changed since version {incident.version}")
        return saved

    def append_event(self, event: IncidentEvent) -> None:
        self.table.transact(self._events([event]))

    def events(self, incident_id: str) -> list[IncidentEvent]:
        return [
            IncidentEvent.model_validate_json(text(item, "data"), extra="ignore")
            for item in self.table.query(f"incident#{incident_id}", prefix="event#")
        ]

    def pending_actions(self) -> list[AlertAction]:
        return [
            AlertAction.model_validate_json(text(item, "data"), extra="ignore")
            for item in self.table.query("outbox")
        ]

    def mark_delivered(self, action_id: str) -> None:
        action = self.table.get(f"action#{action_id}", "action")
        if action is not None:
            self.table.client.delete_item(
                TableName=self.table.name, Key=key("outbox", text(action, "queued"))
            )

    def add_approval(self, approval: Approval) -> None:
        approval_item = item(
            f"approval#{approval.id}",
            "approval",
            data={"S": approval.model_dump_json()},
            used={"BOOL": False},
        )
        self.table.transact([self.table.put(approval_item, "attribute_not_exists(pk)")])

    def use_approval(self, approval_id: str, used_at: datetime) -> Approval | None:
        found = self.table.get(f"approval#{approval_id}", "approval")
        if found is None or found["used"].get("BOOL"):
            return None
        used = Approval.model_validate_json(text(found, "data"), extra="ignore").model_copy(
            update={"used_at": used_at}
        )
        marked = self.table.transact(
            [
                {
                    "Update": {
                        "TableName": self.table.name,
                        "Key": key(f"approval#{approval_id}", "approval"),
                        "UpdateExpression": "SET used = :true, #data = :data",
                        "ConditionExpression": "used = :false",
                        "ExpressionAttributeNames": {"#data": "data"},
                        "ExpressionAttributeValues": {
                            ":true": {"BOOL": True},
                            ":false": {"BOOL": False},
                            ":data": {"S": used.model_dump_json()},
                        },
                    }
                }
            ]
        )
        return used if marked else None

    def _incident(self, incident: Incident) -> "Item":
        return item(
            f"incident#{incident.id}",
            "incident",
            data={"S": incident.model_dump_json()},
            version={"N": str(incident.version)},
        )

    def _links(self, incident: Incident) -> list["Write"]:
        opened = f"{sortable(incident.opened_at)}#{incident.id}"
        return [
            self.table.put(
                item(f"alert#{ref.source}#{ref.source_alert_id}", opened, id={"S": incident.id})
            )
            for ref in incident.alerts
        ]

    def _events(self, events: Sequence[IncidentEvent]) -> list["Write"]:
        return [
            self.table.put(
                item(
                    f"incident#{event.incident_id}",
                    f"event#{self.table.sequence()}#{event.id}",
                    data={"S": event.model_dump_json()},
                )
            )
            for event in events
        ]


CONFLICT_ATTEMPTS = 30
"""How often a launch is counted again after a concurrent launch's transaction won."""


class DynamoLaunchQuota:
    """Two counters per day, the total and the person's, raised together in one transaction whose
    conditions are the limits."""

    def __init__(self, table: Table):
        self.table = table

    def _count(self, day: date, sk: str, limit: int | None) -> "Write":
        values: Item = {":one": {"N": "1"}}
        update: UpdateTypeDef = {
            "TableName": self.table.name,
            "Key": key(f"launches#{day.isoformat()}", sk),
            "UpdateExpression": "ADD launches :one",
            "ExpressionAttributeValues": values,
        }
        if limit is not None:
            update["ConditionExpression"] = "attribute_not_exists(launches) OR launches < :limit"
            values[":limit"] = {"N": str(limit)}
        return {"Update": update}

    def take(
        self, person: str, day: date, per_person: int | None, total: int | None
    ) -> LaunchLimit | None:
        limits: list[LaunchLimit] = ["person", "total"]
        writes = [
            self._count(day, f"person#{person}", per_person),
            self._count(day, "total", total),
        ]
        attempt = 1
        while True:
            try:
                self.table.client.transact_write_items(TransactItems=writes)
                return None
            except ClientError as error:
                reasons = error.response.get("CancellationReasons", [])
                for limit, reason in zip(limits, reasons, strict=False):
                    if reason.get("Code") == "ConditionalCheckFailed":
                        return limit
                conflict = any(reason.get("Code") == "TransactionConflict" for reason in reasons)
                if not conflict or attempt == CONFLICT_ATTEMPTS:
                    raise
            # Launches at the same moment all raise the day's total, so DynamoDB cancels all but
            # one; the rest try again a moment later, at random so they spread out.
            time.sleep(random.uniform(0.01, 0.05) * min(attempt, 5))
            attempt += 1


class DynamoSettingsStore:
    def __init__(self, table: Table):
        self.table = table

    def load(self) -> Settings:
        item = self.table.get("settings", "settings")
        return (
            Settings()
            if item is None
            else Settings.model_validate_json(text(item, "data"), extra="ignore")
        )

    def save(self, settings: Settings) -> None:
        self.table.client.put_item(
            TableName=self.table.name,
            Item=item("settings", "settings", data={"S": settings.model_dump_json()}),
        )
