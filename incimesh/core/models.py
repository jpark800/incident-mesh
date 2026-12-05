"""Domain models shared by the core and every adapter."""

import hashlib
import json
import secrets
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Literal, Self, cast

import yaml
from pydantic import (
    AnyHttpUrl,
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    WithJsonSchema,
    field_validator,
    model_validator,
)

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
IncidentDecision = Literal["acknowledge", "approve", "resolve", "escalate"]
"""What a person decides on an incident, from the dashboard, Slack or the CLI."""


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
    metric: str | None = None
    """The metric the alert watches, when the source reports one."""
    threshold: float | None = None
    """The value above which the alert fires."""
    url: AnyHttpUrl | None = None
    """Where the alert can be seen in its own system, when the source gives a link."""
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


PARAMS_SCHEMA: dict[str, Any] = {
    "type": "object",
    "description": (
        "Set the parameters the action takes and leave the others null: rollback_deploy takes "
        "service and to_version, toggle_feature_flag takes service, flag and enabled, and "
        "set_concurrency takes service and limit."
    ),
    "properties": {
        "service": {"type": "string"},
        "to_version": {"type": ["string", "null"]},
        "flag": {"type": ["string", "null"]},
        "enabled": {"type": ["boolean", "null"]},
        "limit": {"type": ["integer", "null"]},
    },
    "required": ["service", "to_version", "flag", "enabled", "limit"],
    "additionalProperties": False,
}
"""What a model fills in for `params`: every action's parameters in one closed object, because
some providers' structured output only accepts objects with fixed keys."""


class ProposedAction(Model):
    name: ActionName
    params: Annotated[dict[str, ParamValue], WithJsonSchema(PARAMS_SCHEMA)]

    @field_validator("params", mode="before")
    @classmethod
    def drop_nulls(cls, params: object) -> object:
        """A model leaves the parameters an action doesn't take as null."""
        if not isinstance(params, dict):
            return params
        return {k: v for k, v in cast(dict[str, object], params).items() if v is not None}

    def params_hash(self) -> str:
        canonical = json.dumps(self.params, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(canonical.encode()).hexdigest()

    def problem(self, service: str) -> str | None:
        """Why the action can't be proposed for an incident on `service`, or None if it can."""
        try:
            params = ACTION_PARAMS[self.name].model_validate(self.params, strict=True)
        except ValidationError as error:
            problems = "; ".join(
                f"{'.'.join(map(str, e['loc']))}: {e['msg'].lower()}" for e in error.errors()
            )
            return f"invalid parameters for {self.name}: {problems}"
        if params.service != service:
            return f"{self.name} targets {params.service}, not {service}"
        return None


class ActionParams(Model):
    service: str


class RollbackParams(ActionParams):
    to_version: str


class FlagParams(ActionParams):
    flag: str
    enabled: bool


class ConcurrencyParams(ActionParams):
    limit: int


ACTION_PARAMS: dict[ActionName, type[ActionParams]] = {
    "rollback_deploy": RollbackParams,
    "toggle_feature_flag": FlagParams,
    "set_concurrency": ConcurrencyParams,
}


class Owner(Model):
    team: str
    rotation: str | None = None


class AlertRef(Model):
    source: str
    source_alert_id: str
    status: AlertStatus
    sequence: int = 0
    """The sequence number of the last AlertAction emitted for this source alert."""
    metric: str | None = None
    threshold: float | None = None
    url: AnyHttpUrl | None = None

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
    proposed_action: ProposedAction | None = None
    """The action the latest diagnosis proposes, which an approval is bound to."""
    version: int = 1


class IncidentEvent(Model):
    id: str
    incident_id: str
    type: str
    at: datetime
    actor: Actor
    data: dict[str, Any] = Field(default_factory=dict)


def every_field_required(schema: dict[str, Any]) -> None:
    """Strict structured output, as OpenAI's, needs every field listed as required; fields that
    can be left out are nullable instead."""
    schema["required"] = list(schema["properties"])


class EvidenceRef(Model):
    model_config = ConfigDict(frozen=True, extra="forbid", json_schema_extra=every_field_required)

    summary: str
    tool: str | None = None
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

    def to_markdown(self) -> str:
        """Frontmatter values are written as JSON, which YAML reads as it is."""
        fields = self.model_dump(mode="json", exclude={"body"})
        frontmatter = "".join(f"{key}: {json.dumps(value)}\n" for key, value in fields.items())
        return f"---\n{frontmatter}---\n\n{self.body}\n"
