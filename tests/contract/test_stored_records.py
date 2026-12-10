"""Records a newer version wrote read here (#170): a field this version doesn't know is ignored, so
a rollback reads what the newer version wrote, and an update deployed over a running one reads what
the older one wrote. Config files and the model's answers stay strict."""

import json
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from incimesh.adapters.aws.dynamodb import DynamoEventStore, DynamoSettingsStore, Table
from incimesh.adapters.local.sqlite import Database, SqliteEventStore, SqliteSettingsStore
from incimesh.core.models import Approval, Principal, RosterEntry, Settings
from incimesh.core.ports import EventStore, SettingsStore
from tests.contract.aws import dynamo_table
from tests.contract.test_event_store import NOW, ack, event, incident


@dataclass
class Stores:
    events: EventStore
    settings: SettingsStore
    rewrite: Callable[[], None]
    """Adds fields this version doesn't know to every stored record, as a newer version would."""


def newer(data: str) -> str:
    record: dict[str, Any] = json.loads(data)
    for alert in record.get("alerts", []):
        alert["added_later"] = True
    return json.dumps(record | {"added_later": {"by": "a newer version"}})


def sqlite_stores(tmp: Path) -> Stores:
    database = Database(tmp / "incimesh.db")

    def rewrite() -> None:
        with sqlite3.connect(tmp / "incimesh.db") as connection:
            for table in ("incidents", "events", "outbox", "approvals", "settings"):
                rows = connection.execute(f"SELECT rowid, data FROM {table}").fetchall()
                connection.executemany(
                    f"UPDATE {table} SET data = ? WHERE rowid = ?",
                    [(newer(data), rowid) for rowid, data in rows],
                )

    return Stores(SqliteEventStore(database), SqliteSettingsStore(database), rewrite)


def dynamo_stores(_: Path) -> Stores:
    table: Table = dynamo_table()

    def rewrite() -> None:
        for item in table.client.scan(TableName=table.name)["Items"]:
            if "data" in item and "S" in item["data"]:
                table.client.update_item(
                    TableName=table.name,
                    Key={"pk": item["pk"], "sk": item["sk"]},
                    UpdateExpression="SET #data = :data",
                    ExpressionAttributeNames={"#data": "data"},
                    ExpressionAttributeValues={":data": {"S": newer(item["data"]["S"])}},
                )

    return Stores(DynamoEventStore(table), DynamoSettingsStore(table), rewrite)


@pytest.fixture(params=[sqlite_stores, dynamo_stores])
def stores(request: pytest.FixtureRequest, tmp_path: Path) -> Stores:
    return request.param(tmp_path)


def test_records_with_fields_from_a_newer_version_read(stores: Stores):
    settings = Settings(roster=(RosterEntry(name="Ana", slack_id="U1"),))
    approval = Approval(
        id="apr-1",
        incident_id="inc-1",
        action_name="rollback_deploy",
        params_hash="abc",
        approver=Principal(type="human", id="user-1"),
        policy_id="default",
        policy_version=1,
        created_at=NOW,
        expires_at=NOW + timedelta(minutes=30),
    )
    stores.events.create_incident(incident(), [event("evt-1")])
    saved = stores.events.update_incident(
        incident(state="acknowledged"), [event("evt-2")], [ack("act-1")]
    )
    stores.events.add_approval(approval)
    stores.settings.save(settings)

    stores.rewrite()

    assert stores.events.get_incident("inc-1") == saved
    assert stores.events.list_incidents() == [saved]
    assert [e.id for e in stores.events.events("inc-1")] == ["evt-1", "evt-2"]
    assert stores.events.pending_actions() == [ack("act-1")]
    assert stores.events.use_approval("apr-1", NOW) == approval.model_copy(update={"used_at": NOW})
    assert stores.settings.load() == settings
