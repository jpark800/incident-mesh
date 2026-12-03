"""Slack, an optional notification destination: one message per incident, kept up to date, with
buttons that roster members click to act (#107).

The message's ID is kept in the incident's event log as a `slack_message` event, so any process
can update it. Locally, clicks arrive through Socket Mode (`incimesh.adapters.local.slack_socket`).
"""

import logging
import threading
from collections.abc import Callable, Sequence
from datetime import datetime
from typing import Any, Protocol

from slack_sdk.errors import SlackApiError

from incimesh.core.approvals import NotAllowed
from incimesh.core.lifecycle import IncidentNotFound, InvalidTransition
from incimesh.core.models import (
    ACTIVE_STATES,
    SYSTEM,
    Incident,
    IncidentDecision,
    IncidentEvent,
    RosterEntry,
    new_id,
    utc_now,
)
from incimesh.core.ports import ConflictError, EventStore

log = logging.getLogger(__name__)

BUTTONS: dict[IncidentDecision, str] = {
    "acknowledge": "Acknowledge",
    "approve": "Approve proposed action",
    "resolve": "Mark resolved",
    "escalate": "Escalate",
}
REFUSED = "Only people on the on-call roster can act on incidents."


class SlackClient(Protocol):
    """The part of `slack_sdk.WebClient` IncidentMesh uses."""

    def chat_postMessage(
        self,
        *,
        channel: str,
        text: str | None = None,
        blocks: Sequence[dict[str, Any]] | None = None,
        thread_ts: str | None = None,
    ) -> Any: ...

    def chat_update(
        self,
        *,
        channel: str,
        ts: str,
        text: str | None = None,
        blocks: Sequence[dict[str, Any]] | None = None,
    ) -> Any: ...

    def chat_postEphemeral(self, *, channel: str, user: str, text: str | None = None) -> Any: ...


def escape(text: str) -> str:
    """Text from alerts and the model, made inert in Slack's markup: no mentions or links."""
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def mention(name: str | None, slack_id: str | None) -> str:
    if slack_id:
        return f"<@{escape(slack_id)}>"
    return escape(name) if name else "nobody on the roster"


def paged(events: Sequence[IncidentEvent]) -> str:
    """The people paged at the latest escalation level."""
    pages = [e for e in events if e.type == "page"]
    if not pages:
        return "nobody yet"
    level = pages[-1].data["level"]
    latest = [e.data for e in pages if e.data["level"] == level]
    return ", ".join(dict.fromkeys(mention(p["to"], p["slack_id"]) for p in latest))


def sources(incident: Incident, events: Sequence[IncidentEvent]) -> str:
    """Each grouped alert's status, with the last action sent back to its source."""
    lines: list[str] = []
    for ref in incident.alerts:
        results = [
            e.data
            for e in events
            if e.type == "alert_action_result"
            and (e.data["source"], e.data["source_alert_id"]) == (ref.source, ref.source_alert_id)
        ]
        last = (
            f", {results[-1]['action']}: {results[-1]['status'].replace('_', ' ')}"
            if results
            else ""
        )
        lines.append(f"• `{escape(ref.source)}` {escape(ref.source_alert_id)}: {ref.status}{last}")
    return "\n".join(lines)


def buttons(incident: Incident) -> list[IncidentDecision]:
    shown: list[IncidentDecision] = []
    if incident.state == "open":
        shown.append("acknowledge")
    if (
        incident.state in ("open", "acknowledged")
        and incident.investigation_status == "awaiting_decision"
        and incident.proposed_action is not None
    ):
        shown.append("approve")
    if incident.state in ACTIVE_STATES:
        shown.append("resolve")
        shown.append("escalate")
    return shown


def message(
    incident: Incident, events: Sequence[IncidentEvent]
) -> tuple[str, list[dict[str, Any]]]:
    """The incident's message: its notification text, and its blocks."""
    owner = incident.owner
    if owner is None:
        team = "no owner listed"
    elif owner.rotation:
        team = f"{escape(owner.team)} (<{escape(owner.rotation)}|on-call rotation>)"
    else:
        team = escape(owner.team)
    fields = {
        "Service": escape(incident.service),
        "State": incident.state,
        "Investigation": (incident.investigation_status or "not started").replace("_", " "),
        "Owning team": team,
        "Paged": paged(events),
    }
    blocks: list[dict[str, Any]] = [
        {"type": "header", "text": {"type": "plain_text", "text": incident.title[:150]}},
        {
            "type": "section",
            "fields": [{"type": "mrkdwn", "text": f"*{k}*\n{v}"} for k, v in fields.items()],
        },
        {
            "type": "section",
            "text": {"type": "mrkdwn", "text": f"*Sources*\n{sources(incident, events)}"},
        },
    ]
    diagnoses = [e.data for e in events if e.type == "diagnosis"]
    if diagnoses:
        diagnosis = diagnoses[-1]
        text = (
            f"*Diagnosis:* {escape(diagnosis['summary'])}\n"
            f"Root cause `{diagnosis['root_cause']}`, {diagnosis['confidence']} confidence"
        )
        action = incident.proposed_action
        if action is not None:
            params = ", ".join(f"{k}={v}" for k, v in action.params.items())
            text += f"\n*Proposed action:* `{action.name}({escape(params)})`"
        blocks.append({"type": "section", "text": {"type": "mrkdwn", "text": text}})
    shown = buttons(incident)
    if shown:
        elements = [
            {
                "type": "button",
                "action_id": decision,
                "value": incident.id,
                "text": {"type": "plain_text", "text": BUTTONS[decision]},
                **({"style": "primary"} if decision == "approve" else {}),
            }
            for decision in shown
        ]
        blocks.append({"type": "actions", "elements": elements})
    blocks.append(
        {"type": "context", "elements": [{"type": "mrkdwn", "text": f"Incident `{incident.id}`"}]}
    )
    return f"{incident.state.capitalize()}: {incident.title}", blocks


def posted(events: Sequence[IncidentEvent]) -> str | None:
    """The `ts` of the incident's Slack message, if it was posted."""
    return next((e.data["ts"] for e in events if e.type == "slack_message"), None)


class SlackNotifier:
    """Posts each incident's message when it is first paged, and updates it as the incident
    changes. A later page is also posted in the message's thread, so the person is notified.

    Slack failures are logged and never stop the incident: the dashboard inbox has every page.
    """

    def __init__(
        self,
        client: SlackClient,
        channel: str,
        store: EventStore,
        clock: Callable[[], datetime] = utc_now,
    ):
        self.client = client
        self.channel = channel
        self.store = store
        self.clock = clock
        self.lock = threading.Lock()

    def page(self, incident: Incident, person: RosterEntry | None) -> None:
        with self.lock:
            events = self.store.events(incident.id)
            ts = posted(events)
            text, blocks = message(incident, events)
            if ts is None:
                self._post(incident, text, blocks)
                return
            self._call(
                self.client.chat_update, channel=self.channel, ts=ts, text=text, blocks=blocks
            )
            who = mention(person.name, person.slack_id) if person else mention(None, None)
            self._call(
                self.client.chat_postMessage,
                channel=self.channel,
                thread_ts=ts,
                text=f"Paging {who} for this incident.",
            )

    def incident_changed(self, incident: Incident) -> None:
        with self.lock:
            events = self.store.events(incident.id)
            ts = posted(events)
            if ts is not None:
                text, blocks = message(incident, events)
                self._call(
                    self.client.chat_update, channel=self.channel, ts=ts, text=text, blocks=blocks
                )

    def _post(self, incident: Incident, text: str, blocks: list[dict[str, Any]]) -> None:
        response = self._call(
            self.client.chat_postMessage, channel=self.channel, text=text, blocks=blocks
        )
        if response is not None:
            self.store.append_event(
                IncidentEvent(
                    id=new_id("evt"),
                    incident_id=incident.id,
                    type="slack_message",
                    at=self.clock(),
                    actor=SYSTEM,
                    data={"channel": self.channel, "ts": response["ts"]},
                )
            )

    @staticmethod
    def _call(method: Callable[..., Any], **arguments: Any) -> Any:
        try:
            return method(**arguments)
        except SlackApiError:
            log.exception("Slack request failed")
            return None


def click(
    decide: Callable[[str, IncidentDecision, str], object],
    roster: Sequence[RosterEntry],
    user_id: str,
    action_id: str,
    incident_id: str,
) -> str | None:
    """Act on a button click as the roster member with that Slack ID. Returns why the click was
    refused, or None if it was carried out."""
    member = next((p for p in roster if p.slack_id == user_id), None)
    decision: IncidentDecision | None = next((d for d in BUTTONS if d == action_id), None)
    if member is None or decision is None:
        return REFUSED
    try:
        decide(incident_id, decision, member.name)
    except (IncidentNotFound, InvalidTransition, ConflictError, NotAllowed) as error:
        return str(error)
    return None
