"""What simulated monitoring systems share: their own state, and applying actions.

The state is kept in SQLite locally (`SqliteSimSystem`) and in DynamoDB on AWS.
"""

import json
from collections.abc import Callable
from datetime import datetime
from typing import Any, Literal, Protocol

from incimesh.adapters.local.sqlite import Database
from incimesh.core.models import AlertAction, AlertActionResult, SourceAction, utc_now

SIM_SCHEMA = """
CREATE TABLE IF NOT EXISTS sim_alerts (
    source TEXT, alert_id TEXT, last_sequence INTEGER NOT NULL DEFAULT 0, state TEXT NOT NULL,
    PRIMARY KEY (source, alert_id));
CREATE TABLE IF NOT EXISTS sim_applied (
    seq INTEGER PRIMARY KEY AUTOINCREMENT, source TEXT NOT NULL, action_id TEXT NOT NULL,
    UNIQUE (source, action_id));
"""

Outcome = tuple[Literal["applied", "failed", "skipped"], str | None]


def apply_effect(state: dict[str, Any], action: AlertAction) -> dict[str, Any]:
    match action.action:
        case "acknowledge":
            return state | {"acknowledged": True}
        case "resolve":
            return state | {"status": "resolved"}
        case "silence":
            until = action.silence_until.isoformat() if action.silence_until else None
            return state | {"silenced_until": until}
        case "unsilence":
            return state | {"silenced_until": None}
        case "annotate":
            return state | {"notes": [*state.get("notes", []), action.note]}


class SimSystem(Protocol):
    """One simulated system's alerts and the actions it has applied."""

    def remember(self, alert_id: str, details: dict[str, Any]) -> None:
        """Merge the details into the alert's state."""
        ...

    def alert(self, alert_id: str) -> dict[str, Any]: ...

    def apply(self, action: AlertAction, allowed: Callable[[AlertAction], bool]) -> Outcome:
        """Apply once per action ID, never older than the last applied, and only if `allowed`."""
        ...

    def applied(self) -> list[str]:
        """The IDs of the actions applied, in order."""
        ...


class SqliteSimSystem:
    def __init__(self, database: Database, source_id: str):
        self.db = database
        self.source_id = source_id

    def remember(self, alert_id: str, details: dict[str, Any]) -> None:
        with self.db.transaction() as db:
            row = db.execute(
                "SELECT state FROM sim_alerts WHERE source = ? AND alert_id = ?",
                (self.source_id, alert_id),
            ).fetchone()
            current: dict[str, Any] = json.loads(row[0]) if row else {}
            state = current | details
            db.execute(
                "INSERT INTO sim_alerts (source, alert_id, state) VALUES (?, ?, ?) "
                "ON CONFLICT (source, alert_id) DO UPDATE SET state = excluded.state",
                (self.source_id, alert_id, json.dumps(state)),
            )

    def alert(self, alert_id: str) -> dict[str, Any]:
        with self.db.transaction() as db:
            row = db.execute(
                "SELECT state FROM sim_alerts WHERE source = ? AND alert_id = ?",
                (self.source_id, alert_id),
            ).fetchone()
        return json.loads(row[0]) if row else {}

    def apply(self, action: AlertAction, allowed: Callable[[AlertAction], bool]) -> Outcome:
        with self.db.transaction() as db:
            if db.execute(
                "SELECT 1 FROM sim_applied WHERE source = ? AND action_id = ?",
                (self.source_id, action.action_id),
            ).fetchone():
                return "applied", "already applied"
            row = db.execute(
                "SELECT last_sequence, state FROM sim_alerts WHERE source = ? AND alert_id = ?",
                (self.source_id, action.source_alert_id),
            ).fetchone()
            last, state = row if row else (0, "{}")
            if action.sequence <= last:
                return "skipped", f"sequence {action.sequence} is not newer than {last}"
            if not allowed(action):
                return "failed", "the approval check failed"
            db.execute(
                "INSERT INTO sim_alerts VALUES (?, ?, ?, ?) ON CONFLICT (source, alert_id) "
                "DO UPDATE SET last_sequence = excluded.last_sequence, state = excluded.state",
                (
                    self.source_id,
                    action.source_alert_id,
                    action.sequence,
                    json.dumps(apply_effect(json.loads(state), action)),
                ),
            )
            db.execute(
                "INSERT INTO sim_applied (source, action_id) VALUES (?, ?)",
                (self.source_id, action.action_id),
            )
        return "applied", None

    def applied(self) -> list[str]:
        with self.db.transaction() as db:
            rows = db.execute(
                "SELECT action_id FROM sim_applied WHERE source = ? ORDER BY seq", (self.source_id,)
            ).fetchall()
        return [action_id for (action_id,) in rows]


class SimSource:
    """The action adapter every simulated source shares. Subclasses add intake and firing."""

    capabilities: frozenset[SourceAction] = frozenset()

    def __init__(
        self,
        source_id: str,
        system: SimSystem,
        approve_silence: Callable[[AlertAction], bool],
        clock: Callable[[], datetime] = utc_now,
    ):
        self.source_id = source_id
        self.system = system
        self.approve_silence = approve_silence
        self.clock = clock

    def apply(self, action: AlertAction) -> AlertActionResult:
        if action.action not in self.capabilities:
            status, detail = "not_supported", None
        else:
            status, detail = self.system.apply(action, self._allowed)
        return AlertActionResult(
            action_id=action.action_id,
            incident_id=action.incident_id,
            source=self.source_id,
            source_alert_id=action.source_alert_id,
            status=status,
            detail=detail,
            at=self.clock(),
        )

    def _allowed(self, action: AlertAction) -> bool:
        return action.action != "silence" or self.approve_silence(action)
