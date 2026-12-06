"""Slack with a fake Slack client: no test calls Slack."""

import dataclasses
import json
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import urlencode

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from slack_sdk.errors import SlackApiError
from slack_sdk.signature import SignatureVerifier

from incimesh.adapters.local import slack_socket
from incimesh.adapters.slack import REFUSED, escape
from incimesh.adapters.slack import message as incident_message
from incimesh.app import composition, main
from incimesh.app.composition import Runtime, build
from incimesh.app.config import Config
from incimesh.core.models import Owner, RosterEntry, Settings
from tests.helpers import Clock, config, current, events, fire, settle

ROSTER = (RosterEntry(name="Ana", slack_id="U0ANA"), RosterEntry(name="Ben", slack_id="U0BEN"))


class FakeSlack:
    def __init__(self, failing: bool = False) -> None:
        self.posts: list[dict[str, Any]] = []
        self.updates: list[dict[str, Any]] = []
        self.ephemeral: list[dict[str, Any]] = []
        self.failing = failing

    def chat_postMessage(self, **message: Any) -> dict[str, str]:
        if self.failing:
            raise SlackApiError("channel_not_found", {"ok": False})
        self.posts.append(message)
        return {"ts": f"1700000000.{len(self.posts):06d}"}

    def chat_update(self, **message: Any) -> dict[str, str]:
        self.updates.append(message)
        return {"ts": message["ts"]}

    def chat_postEphemeral(self, **message: Any) -> dict[str, str]:
        self.ephemeral.append(message)
        return {}


def slack_config(data_dir: Path) -> Config:
    return config(data_dir).model_copy(
        update={
            "slack_bot_token": SecretStr("xoxb-test"),
            "slack_app_token": SecretStr("xapp-test"),
            "slack_channel": "C0INCIDENTS",
        }
    )


def slack_runtime(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake: FakeSlack, clock: Clock | None = None
) -> Runtime:
    monkeypatch.setattr(composition, "WebClient", lambda token: fake)
    runtime = build(slack_config(tmp_path), clock=clock or Clock())
    runtime.settings.save(Settings(roster=ROSTER))
    return runtime


def text(blocks: list[dict[str, Any]]) -> str:
    return str(blocks)


def buttons(blocks: list[dict[str, Any]]) -> list[str]:
    actions = [b for b in blocks if b["type"] == "actions"]
    return [e["text"]["text"] for e in actions[0]["elements"]] if actions else []


def test_one_message_per_incident_mentions_the_person_paged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    fake = FakeSlack()
    runtime = slack_runtime(tmp_path, monkeypatch, fake)

    incident = fire(runtime, "bad-deploy-checkout")
    settle(runtime)

    [post] = fake.posts
    assert post["channel"] == "C0INCIDENTS" and "thread_ts" not in post
    assert "<@U0ANA>" in text(post["blocks"])
    assert "payments" in text(post["blocks"])
    assert buttons(post["blocks"]) == ["Acknowledge", "Mark resolved", "Escalate"]
    [message] = events(runtime, incident.id, "slack_message")
    assert message.data == {"channel": "C0INCIDENTS", "ts": "1700000000.000001"}


def test_the_owner_links_to_its_rotation_only_when_it_has_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    runtime = slack_runtime(tmp_path, monkeypatch, FakeSlack())
    incident = fire(runtime, "bad-deploy-checkout")
    rotation = "https://oncall.example.com/payments"
    linked = incident.model_copy(update={"owner": Owner(team="payments", rotation=rotation)})

    _, plain = incident_message(incident, [])
    _, with_link = incident_message(linked, [])

    assert "payments" in text(plain) and "on-call rotation" not in text(plain)
    assert f"<{rotation}|on-call rotation>" in text(with_link)


def test_the_message_follows_the_investigation_and_each_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    fake = FakeSlack()
    runtime = slack_runtime(tmp_path, monkeypatch, fake)
    incident = fire(runtime, "bad-deploy-checkout")
    settle(runtime)

    latest = fake.updates[-1]
    assert latest["ts"] == "1700000000.000001"
    assert buttons(latest["blocks"]) == [
        "Acknowledge",
        "Approve proposed action",
        "Mark resolved",
        "Escalate",
    ]
    assert "rollback_deploy(service=checkout, to_version=v1.4.1)" in text(latest["blocks"])

    assert runtime.slack_click("U0ANA", "acknowledge", incident.id) is None
    settle(runtime)

    blocks = text(fake.updates[-1]["blocks"])
    assert "acknowledge: not supported" in blocks and "acknowledge: applied" in blocks
    assert buttons(fake.updates[-1]["blocks"]) == [
        "Approve proposed action",
        "Mark resolved",
        "Escalate",
    ]
    assert runtime.slack_click("U0ANA", "approve", incident.id) is None
    settle(runtime)
    assert current(runtime, incident.id).state == "closed"
    assert buttons(fake.updates[-1]["blocks"]) == []
    assert len(fake.posts) == 1


def test_a_later_page_mentions_the_next_person_in_the_thread(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    fake = FakeSlack()
    runtime = slack_runtime(tmp_path, monkeypatch, fake)
    incident = fire(runtime, "bad-deploy-checkout")

    assert runtime.slack_click("U0ANA", "escalate", incident.id) is None

    thread = [p for p in fake.posts if "thread_ts" in p]
    assert thread == [
        {
            "channel": "C0INCIDENTS",
            "thread_ts": "1700000000.000001",
            "text": "Paging <@U0BEN> for this incident.",
        }
    ]
    assert "<@U0BEN>" in text(fake.updates[-1]["blocks"])


def test_only_roster_members_can_click(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    fake = FakeSlack()
    runtime = slack_runtime(tmp_path, monkeypatch, fake)
    incident = fire(runtime, "bad-deploy-checkout")
    settle(runtime)

    assert runtime.slack_click("U0STRANGER", "approve", incident.id) == REFUSED
    assert runtime.slack_click("U0ANA", "delete_everything", incident.id) == REFUSED
    assert current(runtime, incident.id).state == "open"
    assert not events(runtime, incident.id, "approved")

    assert runtime.slack_click("U0BEN", "approve", incident.id) is None
    [approved] = events(runtime, incident.id, "approved")
    assert approved.actor.id == "Ben"
    assert "can't" in (runtime.slack_click("U0ANA", "acknowledge", incident.id) or "")


def test_text_from_alerts_and_models_cannot_mention_or_link():
    assert escape("<!channel> & <@U0ANA> <https://x|y>") == (
        "&lt;!channel&gt; &amp; &lt;@U0ANA&gt; &lt;https://x|y&gt;"
    )


def test_a_slack_failure_never_stops_the_incident(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    runtime = slack_runtime(tmp_path, monkeypatch, FakeSlack(failing=True))

    incident = fire(runtime, "bad-deploy-checkout")
    settle(runtime)

    assert current(runtime, incident.id).investigation_status == "awaiting_decision"
    assert events(runtime, incident.id, "page")
    assert not events(runtime, incident.id, "slack_message")


def test_slack_is_on_only_with_both_tokens_and_a_channel(tmp_path: Path):
    assert build(config(tmp_path)).slack is None
    assert (
        Config.from_env(
            {"SLACK_BOT_TOKEN": "", "SLACK_APP_TOKEN": "", "INCIMESH_SLACK_CHANNEL": ""}
        )
        == Config()
    )
    read = Config.from_env(
        {"SLACK_BOT_TOKEN": "xoxb-1", "SLACK_APP_TOKEN": "xapp-1", "INCIMESH_SLACK_CHANNEL": "C1"}
    )
    assert read.slack_bot_token is not None and read.slack_bot_token.get_secret_value() == "xoxb-1"
    assert "xoxb-1" not in repr(read)
    assert read.slack_channel == "C1"


def test_socket_mode_acknowledges_and_explains_refused_clicks():
    fake = FakeSlack()
    clicks: list[tuple[str, str, str]] = []

    def click(user: str, action: str, incident_id: str) -> str | None:
        clicks.append((user, action, incident_id))
        return None if user == "U0ANA" else REFUSED

    acked: list[str] = []
    socket = SimpleNamespace(send_socket_mode_response=lambda r: acked.append(r.envelope_id))
    receive = slack_socket.listener(click, fake)
    payload = {
        "type": "block_actions",
        "user": {"id": "U0STRANGER"},
        "channel": {"id": "C0INCIDENTS"},
        "actions": [{"action_id": "approve", "value": "inc-1"}],
    }

    receive(socket, SimpleNamespace(type="interactive", envelope_id="env-1", payload=payload))
    receive(socket, SimpleNamespace(type="events_api", envelope_id="env-2", payload={}))

    assert acked == ["env-1"]
    assert clicks == [("U0STRANGER", "approve", "inc-1")]
    assert fake.ephemeral == [{"channel": "C0INCIDENTS", "user": "U0STRANGER", "text": REFUSED}]


def test_the_server_opens_socket_mode_when_slack_is_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    runtime = slack_runtime(tmp_path, monkeypatch, FakeSlack())
    opened: list[str] = []
    closed: list[bool] = []

    def connect(token: str, web: Any, click: Any) -> SimpleNamespace:
        opened.append(token)
        return SimpleNamespace(close=lambda: closed.append(True))

    monkeypatch.setattr(main.slack_socket, "connect", connect)

    with TestClient(main.create_app(runtime, tick_seconds=0.05)) as client:
        assert client.get("/api/health").status_code == 200

    assert opened == ["xapp-test"] and closed == [True]


def signed_click(
    secret: str, user: str, action: str, incident_id: str
) -> tuple[bytes, dict[str, str]]:
    """A block_actions request as Slack sends it over HTTP, signed with the signing secret."""
    payload = {
        "type": "block_actions",
        "user": {"id": user},
        "channel": {"id": "C0INCIDENTS"},
        "actions": [{"action_id": action, "value": incident_id}],
    }
    body = urlencode({"payload": json.dumps(payload)}).encode()
    timestamp = str(int(time.time()))
    signature = SignatureVerifier(secret).generate_signature(timestamp=timestamp, body=body)
    assert signature is not None
    return body, {
        "X-Slack-Request-Timestamp": timestamp,
        "X-Slack-Signature": signature,
        "Content-Type": "application/x-www-form-urlencoded",
    }


def test_clicks_over_http_are_queued_then_carried_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    fake = FakeSlack()
    runtime = slack_runtime(tmp_path, monkeypatch, fake)
    config = runtime.config.model_copy(update={"slack_signing_secret": SecretStr("s3cret")})
    runtime = dataclasses.replace(runtime, config=config)
    client = TestClient(main.create_app(runtime, background=False))
    incident = fire(runtime, "bad-deploy-checkout")

    body, headers = signed_click("s3cret", "U0ANA", "acknowledge", incident.id)
    assert client.post("/api/slack/interactions", content=body, headers=headers).status_code == 200
    assert current(runtime, incident.id).state == "open"
    settle(runtime)
    assert current(runtime, incident.id).state == "acknowledged"

    body, headers = signed_click("s3cret", "U0STRANGER", "resolve", incident.id)
    client.post("/api/slack/interactions", content=body, headers=headers)
    settle(runtime)
    assert fake.ephemeral[-1]["text"] == REFUSED

    body, headers = signed_click("wrong", "U0ANA", "resolve", incident.id)
    assert client.post("/api/slack/interactions", content=body, headers=headers).status_code == 401
    assert client.post("/api/slack/interactions", content=body).status_code == 401  # unsigned
