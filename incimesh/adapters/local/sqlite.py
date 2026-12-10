"""SQLite implementations of the event store, settings store and scheduler."""

import json
import sqlite3
from collections.abc import Generator, Mapping, Sequence
from contextlib import closing, contextmanager
from datetime import UTC, date, datetime
from pathlib import Path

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

SCHEMA = """
CREATE TABLE IF NOT EXISTS incidents (
    id TEXT PRIMARY KEY, service TEXT NOT NULL, state TEXT NOT NULL,
    opened_at TEXT NOT NULL, version INTEGER NOT NULL, data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS events (
    seq INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT UNIQUE NOT NULL,
    incident_id TEXT NOT NULL, data TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS events_by_incident ON events (incident_id, seq);
CREATE TABLE IF NOT EXISTS outbox (
    seq INTEGER PRIMARY KEY AUTOINCREMENT, action_id TEXT UNIQUE NOT NULL,
    data TEXT NOT NULL, delivered INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS approvals (
    id TEXT PRIMARY KEY, data TEXT NOT NULL, used INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS alerts_seen (
    source TEXT, source_alert_id TEXT, status TEXT, fired_at TEXT,
    PRIMARY KEY (source, source_alert_id, status, fired_at));
CREATE TABLE IF NOT EXISTS settings (id INTEGER PRIMARY KEY CHECK (id = 1), data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS jobs (key TEXT PRIMARY KEY, run_at TEXT NOT NULL, payload TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS launches (
    day TEXT NOT NULL, person TEXT NOT NULL, count INTEGER NOT NULL, PRIMARY KEY (day, person));
"""


def timestamp(value: datetime) -> str:
    return value.astimezone(UTC).isoformat()


class Database:
    """One SQLite file. Each call opens its own connection, so threads and processes share it."""

    def __init__(self, path: Path, schema: str = SCHEMA):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(path)) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript(schema)

    @contextmanager
    def transaction(self) -> Generator[sqlite3.Connection]:
        db = sqlite3.connect(self.path, timeout=30, isolation_level=None)
        try:
            db.execute("BEGIN IMMEDIATE")
            yield db
            db.execute("COMMIT")
        except BaseException:
            db.execute("ROLLBACK")
            raise
        finally:
            db.close()


class SqliteEventStore:
    def __init__(self, database: Database):
        self.db = database

    def create_incident(self, incident: Incident, events: Sequence[IncidentEvent]) -> None:
        with self.db.transaction() as db:
            db.execute(
                "INSERT INTO incidents VALUES (?, ?, ?, ?, ?, ?)",
                (
                    incident.id,
                    incident.service,
                    incident.state,
                    timestamp(incident.opened_at),
                    incident.version,
                    incident.model_dump_json(),
                ),
            )
            self._insert_events(db, events)

    def get_incident(self, incident_id: str) -> Incident | None:
        return self._one("SELECT data FROM incidents WHERE id = ?", (incident_id,))

    def list_incidents(self, limit: int = 50) -> list[Incident]:
        with self.db.transaction() as db:
            rows = db.execute(
                "SELECT data FROM incidents ORDER BY opened_at DESC LIMIT ?", (limit,)
            ).fetchall()
        return [Incident.model_validate_json(data, extra="ignore") for (data,) in rows]

    def find_open_incident(self, service: str, since: datetime) -> Incident | None:
        placeholders = ", ".join("?" for _ in ACTIVE_STATES)
        return self._one(
            "SELECT data FROM incidents WHERE service = ? AND opened_at >= ? "
            f"AND state IN ({placeholders}) ORDER BY opened_at DESC LIMIT 1",
            (service, timestamp(since), *ACTIVE_STATES),
        )

    def find_incident_for_alert(self, source: str, source_alert_id: str) -> Incident | None:
        return self._one(
            "SELECT i.data FROM incidents i, json_each(i.data, '$.alerts') a "
            "WHERE json_extract(a.value, '$.source') = ? "
            "AND json_extract(a.value, '$.source_alert_id') = ? "
            "ORDER BY i.opened_at DESC LIMIT 1",
            (source, source_alert_id),
        )

    def record_alert(self, alert: AlertEvent) -> bool:
        with self.db.transaction() as db:
            cursor = db.execute(
                "INSERT OR IGNORE INTO alerts_seen VALUES (?, ?, ?, ?)",
                (alert.source, alert.source_alert_id, alert.status, timestamp(alert.fired_at)),
            )
            return cursor.rowcount == 1

    def update_incident(
        self,
        incident: Incident,
        events: Sequence[IncidentEvent] = (),
        actions: Sequence[AlertAction] = (),
    ) -> Incident:
        saved = incident.model_copy(update={"version": incident.version + 1})
        with self.db.transaction() as db:
            cursor = db.execute(
                "UPDATE incidents SET state = ?, version = ?, data = ? "
                "WHERE id = ? AND version = ?",
                (
                    saved.state,
                    saved.version,
                    saved.model_dump_json(),
                    incident.id,
                    incident.version,
                ),
            )
            if cursor.rowcount != 1:
                raise ConflictError(
                    f"incident {incident.id} changed since version {incident.version}"
                )
            self._insert_events(db, events)
            db.executemany(
                "INSERT INTO outbox (action_id, data) VALUES (?, ?)",
                [(action.action_id, action.model_dump_json()) for action in actions],
            )
        return saved

    def append_event(self, event: IncidentEvent) -> None:
        with self.db.transaction() as db:
            self._insert_events(db, [event])

    def events(self, incident_id: str) -> list[IncidentEvent]:
        with self.db.transaction() as db:
            rows = db.execute(
                "SELECT data FROM events WHERE incident_id = ? ORDER BY seq", (incident_id,)
            ).fetchall()
        return [IncidentEvent.model_validate_json(data, extra="ignore") for (data,) in rows]

    def pending_actions(self) -> list[AlertAction]:
        with self.db.transaction() as db:
            rows = db.execute("SELECT data FROM outbox WHERE delivered = 0 ORDER BY seq").fetchall()
        return [AlertAction.model_validate_json(data, extra="ignore") for (data,) in rows]

    def mark_delivered(self, action_id: str) -> None:
        with self.db.transaction() as db:
            db.execute("UPDATE outbox SET delivered = 1 WHERE action_id = ?", (action_id,))

    def add_approval(self, approval: Approval) -> None:
        with self.db.transaction() as db:
            db.execute(
                "INSERT INTO approvals (id, data) VALUES (?, ?)",
                (approval.id, approval.model_dump_json()),
            )

    def use_approval(self, approval_id: str, used_at: datetime) -> Approval | None:
        with self.db.transaction() as db:
            row = db.execute(
                "SELECT data FROM approvals WHERE id = ? AND used = 0", (approval_id,)
            ).fetchone()
            if row is None:
                return None
            used = Approval.model_validate_json(row[0], extra="ignore").model_copy(
                update={"used_at": used_at}
            )
            db.execute(
                "UPDATE approvals SET used = 1, data = ? WHERE id = ?",
                (used.model_dump_json(), approval_id),
            )
        return used

    def _one(self, query: str, params: Sequence[object]) -> Incident | None:
        with self.db.transaction() as db:
            row = db.execute(query, params).fetchone()
        return None if row is None else Incident.model_validate_json(row[0], extra="ignore")

    @staticmethod
    def _insert_events(db: sqlite3.Connection, events: Sequence[IncidentEvent]) -> None:
        db.executemany(
            "INSERT INTO events (id, incident_id, data) VALUES (?, ?, ?)",
            [(event.id, event.incident_id, event.model_dump_json()) for event in events],
        )


class SqliteSettingsStore:
    def __init__(self, database: Database):
        self.db = database

    def load(self) -> Settings:
        with self.db.transaction() as db:
            row = db.execute("SELECT data FROM settings WHERE id = 1").fetchone()
        return Settings() if row is None else Settings.model_validate_json(row[0], extra="ignore")

    def save(self, settings: Settings) -> None:
        with self.db.transaction() as db:
            db.execute(
                "INSERT OR REPLACE INTO settings VALUES (1, ?)", (settings.model_dump_json(),)
            )


class SqliteLaunchQuota:
    """Each person's launches on a day; the day's total is their sum."""

    def __init__(self, database: Database):
        self.db = database

    def take(
        self, person: str, day: date, per_person: int | None, total: int | None
    ) -> LaunchLimit | None:
        with self.db.transaction() as db:
            mine, everyone = db.execute(
                "SELECT COALESCE(SUM(count) FILTER (WHERE person = ?), 0), COALESCE(SUM(count), 0)"
                " FROM launches WHERE day = ?",
                (person, day.isoformat()),
            ).fetchone()
            if per_person is not None and mine >= per_person:
                return "person"
            if total is not None and everyone >= total:
                return "total"
            db.execute(
                "INSERT INTO launches VALUES (?, ?, 1)"
                " ON CONFLICT (day, person) DO UPDATE SET count = count + 1",
                (day.isoformat(), person),
            )
        return None


class LocalScheduler:
    """Jobs kept in SQLite and run by the server's worker loop, which calls run_due every second."""

    def __init__(self, database: Database):
        self.db = database

    def schedule(self, key: str, run_at: datetime, payload: Mapping[str, str]) -> None:
        with self.db.transaction() as db:
            db.execute(
                "INSERT OR REPLACE INTO jobs VALUES (?, ?, ?)",
                (key, timestamp(run_at), json.dumps(dict(payload))),
            )

    def cancel(self, key: str) -> None:
        with self.db.transaction() as db:
            db.execute("DELETE FROM jobs WHERE key = ?", (key,))

    def run_due(self, now: datetime) -> list[dict[str, str]]:
        """Remove the jobs due at `now` and return their payloads, oldest first."""
        with self.db.transaction() as db:
            rows = db.execute(
                "SELECT key, payload FROM jobs WHERE run_at <= ? ORDER BY run_at", (timestamp(now),)
            ).fetchall()
            db.executemany("DELETE FROM jobs WHERE key = ?", [(key,) for key, _ in rows])
        return [json.loads(payload) for _, payload in rows]
