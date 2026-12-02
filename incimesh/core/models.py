"""Domain models shared by the core and every adapter."""

import hashlib
import json
import secrets
from datetime import UTC, datetime, timedelta
from typing import Any, Literal, Self

import yaml
from pydantic import BaseModel, ConfigDict, Field, model_validator

AlertType = Literal["error_rate", "latency", "saturation"]
RootCause = Literal[
    "bad_deploy",
    "feature_flag",
    "traffic_surge",
    "dependency_outage",
    "transient",
    "monitoring_issue",
    "infrastructure",
    "unknown",
]
ActionName = Literal["rollback_deploy", "toggle_feature_flag", "set_concurrency"]
ActionTaken = Literal["rollback_deploy", "toggle_feature_flag", "set_concurrency", "none"]
SourceAction = Literal["acknowledge", "resolve", "silence", "unsilence", "annotate"]
IncidentState = Literal["open", "acknowledged", "mitigating", "resolved", "closed"]
InvestigationStatus = Literal["running", "awaiting_decision", "done", "failed"]
Confidence = Literal["low", "medium", "high"]
AlertStatus = Literal["firing", "resolved"]
ParamValue = str | int | bool
ACTIVE_STATES: tuple[IncidentState, ...] = ("open", "acknowledged", "mitigating")


def new_id(prefix: str) -> str:
    return f"{prefix}-{secrets.token_hex(4)}"


def utc_now() -> datetime:
    return datetime.now(UTC)


class Model(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class Actor(Model):
    type: Literal["human", "agent", "system"]
    id: str


SYSTEM = Actor(type="system", id="incimesh")


class Principal(Model):
    type: Literal["human", "agent", "policy"]
    id: str


class RosterEntry(Model):
    name: str
    slack_id: str | None = None
    email: str | None = None


class Settings(Model):
    roster: tuple[RosterEntry, ...] = ()
    escalation_timeout: timedelta = timedelta(minutes=10)


class AlertEvent(Model):
    source: str
    source_alert_id: str
    status: AlertStatus
    service: str
    alert_type: AlertType
    summary: str
    fired_at: datetime
    payload_ref: str | None = None


class AlertAction(Model):
    action_id: str
    sequence: int = Field(ge=1)
    incident_id: str
    source: str
    source_alert_id: str
    action: SourceAction
    silence_until: datetime | None = None
    note: str | None = None
    actor: Actor
    cause_event_id: str
    approval_id: str | None = None

    @model_validator(mode="after")
    def silence_needs_approval(self) -> Self:
        if self.action == "silence" and (self.approval_id is None or self.silence_until is None):
            raise ValueError("silence requires an approval_id and silence_until")
        return self


class AlertActionResult(Model):
    action_id: str
    incident_id: str
    source: str
    source_alert_id: str
    status: Literal["applied", "not_supported", "failed", "skipped"]
    detail: str | None = None
    at: datetime


class Owner(Model):
    team: str
    rotation: str | None = None


class AlertRef(Model):
    source: str
    source_alert_id: str
    status: AlertStatus
    sequence: int = 0
    """The sequence number of the last AlertAction emitted for this source alert."""

    def is_for(self, source: str, source_alert_id: str) -> bool:
        return (self.source, self.source_alert_id) == (source, source_alert_id)


class Incident(Model):
    id: str
    service: str
    alert_type: AlertType
    title: str
    state: IncidentState = "open"
    investigation_status: InvestigationStatus | None = None
    alerts: tuple[AlertRef, ...]
    opened_at: datetime
    owner: Owner | None = None
    escalation_level: int = 0
    """The roster position paged last; past the end of the roster, everyone is paged."""
    version: int = 1


class IncidentEvent(Model):
    id: str
    incident_id: str
    type: str
    at: datetime
    actor: Actor
    data: dict[str, Any] = Field(default_factory=dict)


class ProposedAction(Model):
    name: ActionName
    params: dict[str, ParamValue]

    def params_hash(self) -> str:
        canonical = json.dumps(self.params, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(canonical.encode()).hexdigest()


class EvidenceRef(Model):
    tool: str
    summary: str
    blob_ref: str | None = None


class Diagnosis(Model):
    summary: str
    root_cause: RootCause
    explanation: str
    evidence: tuple[EvidenceRef, ...]
    confidence: Confidence
    proposed_action: ProposedAction | None


class ApprovalPolicy(Model):
    id: str
    version: int
    approver_types: frozenset[Literal["human", "agent", "policy"]]
    roster_only: bool


DEFAULT_POLICY = ApprovalPolicy(
    id="default", version=1, approver_types=frozenset({"human"}), roster_only=True
)


class Approval(Model):
    id: str
    incident_id: str
    action_name: ActionName | Literal["silence"]
    params_hash: str
    approver: Principal
    policy_id: str
    policy_version: int
    created_at: datetime
    expires_at: datetime
    used_at: datetime | None = None

    def matches(self, incident_id: str, action: ProposedAction) -> bool:
        return (
            self.incident_id == incident_id
            and self.action_name == action.name
            and self.params_hash == action.params_hash()
        )


class MemoryDocument(Model):
    id: str
    collection: Literal["runbooks", "incidents"]
    title: str
    service: str
    alert_types: tuple[AlertType, ...]
    text: str


class Resolution(Model):
    """A closed incident as stored in memory: frontmatter fields plus the Markdown body."""

    id: str
    title: str
    service: str
    alert_types: tuple[AlertType, ...]
    sources: tuple[str, ...]
    root_cause: RootCause
    action_taken: ActionTaken
    opened_at: datetime
    resolved_at: datetime
    body: str

    @classmethod
    def from_markdown(cls, text: str) -> Self:
        _, frontmatter, body = text.split("---\n", 2)
        return cls.model_validate({**yaml.safe_load(frontmatter), "body": body.strip()})
