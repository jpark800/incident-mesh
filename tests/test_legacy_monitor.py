"""The simulated legacy monitor on AWS (#140): its Lambda, and IncidentMesh's adapter for its API.

The intake and action contract suites also run against the adapter, with the Lambda behind it
(`legacy_monitor_api_*` in tests/contract/aws.py).
"""

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import boto3
import pytest
from moto import mock_aws

from incimesh.core.models import Actor, AlertAction
from incimesh.core.scenario import ScenarioAlert
from incimesh.sources.sim_legacy_monitor.remote import LegacyMonitorApi, MonitorUnavailable
from tests.contract import aws as contract
from tests.contract.aws import LegacyMonitor

CHECK = "chk-checkout-http-5xx"
ALERT = ScenarioAlert(
    source="legacy-monitor", check="checkout-http-5xx", summary="checkout 5xx above 5%"
)
AT = datetime(2026, 12, 4, 12, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def fake_aws(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.delenv("AWS_PROFILE", raising=False)
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    with mock_aws():
        yield


@pytest.fixture
def monitor() -> LegacyMonitor:
    return contract.legacy_monitor()


@pytest.fixture
def api(monitor: LegacyMonitor) -> LegacyMonitorApi:
    source = contract.legacy_monitor_api(monitor)
    source.fire(ALERT, "checkout", AT)
    return source


def action(name: str, sequence: int, **more: Any) -> AlertAction:
    return AlertAction.model_validate(
        {
            "action_id": f"act-{sequence}",
            "sequence": sequence,
            "incident_id": "inc-1",
            "source": "source-1",
            "source_alert_id": CHECK,
            "action": name,
            "actor": Actor(type="human", id="Ana"),
            "cause_event_id": "evt-1",
        }
        | more
    )


def applied(monitor: LegacyMonitor) -> list[str]:
    """The actions the monitor itself applied to the check, in order."""
    table = boto3.resource("dynamodb", region_name=contract.REGION).Table(
        monitor.environment["TABLE"]
    )
    found = table.query(
        KeyConditionExpression="pk = :pk AND begins_with(sk, :action)",
        ExpressionAttributeValues={":pk": f"check#{CHECK}", ":action": "action#"},
    )["Items"]
    return [
        str(item["sk"]).removeprefix("action#") for item in sorted(found, key=lambda i: i["order"])
    ]


def page(monitor: LegacyMonitor, path: str) -> str:
    found = monitor.call("GET", path, key="")
    assert found["statusCode"] == 200
    assert found["headers"]["Content-Security-Policy"].startswith("default-src 'none'")
    return found["body"]


def test_firing_sends_the_monitors_webhook_with_a_link_to_the_check(
    api: LegacyMonitorApi, monitor: LegacyMonitor
):
    [sent] = monitor.sent
    assert sent == {
        "check_id": CHECK,
        "check": "checkout-http-5xx",
        "service": "checkout",
        "state": "CRITICAL",
        "message": "checkout 5xx above 5%",
        "at": AT.isoformat(),
        "url": f"https://legacy-monitor.example/checks/{CHECK}",
    }
    [event] = api.to_events(sent)
    assert (event.status, event.alert_type, str(event.url)) == ("firing", "error_rate", sent["url"])
    assert "CRITICAL" in page(monitor, "/")
    assert "checkout 5xx above 5%" in page(monitor, f"/checks/{CHECK}")


def test_the_api_needs_the_key_and_the_pages_dont(api: LegacyMonitorApi, monitor: LegacyMonitor):
    body = {"action_id": "act-1", "sequence": 1, "action": "acknowledge"}
    path = f"/api/checks/{CHECK}/actions"

    assert monitor.call("POST", path, body, key="")["statusCode"] == 401
    assert monitor.call("POST", path, body, key="wrong")["statusCode"] == 401
    assert monitor.call("GET", "/", key="")["statusCode"] == 200
    assert monitor.call("GET", "/checks/<script>")["statusCode"] == 404
    assert monitor.call("GET", "/checks/chk-unknown")["statusCode"] == 404
    assert monitor.call("POST", "/api/checks/chk-x/delete", {})["statusCode"] == 404
    assert monitor.call("POST", path, {"action_id": "act-1", "action": "page"})["statusCode"] == 400
    assert applied(monitor) == []


def test_the_monitor_applies_each_action_once_and_in_order(monitor: LegacyMonitor):
    path = f"/api/checks/{CHECK}/actions"
    contract.legacy_monitor_api(monitor).fire(ALERT, "checkout", AT)

    def send(action_id: str, sequence: int) -> Any:
        body = {"action_id": action_id, "sequence": sequence, "action": "acknowledge"}
        return monitor.call("POST", path, body)["body"]

    assert '"applied"' in send("act-2", 2)
    assert "already applied" in send("act-2", 2)
    assert "sequence 1 is not newer than 2" in send("act-1", 1)
    assert applied(monitor) == ["act-2"]


def test_actions_change_the_check_and_a_resolve_echoes_once(
    api: LegacyMonitorApi, monitor: LegacyMonitor
):
    api.apply(action("acknowledge", 1))
    api.apply(action("annotate", 2, note="Rolling back to v1.4.1 <b>now</b>"))
    api.apply(action("resolve", 3))
    api.apply(action("resolve", 4))

    assert applied(monitor) == ["act-1", "act-2", "act-3", "act-4"]
    [_, echo] = monitor.sent
    assert (echo["state"], echo["check_id"]) == ("OK", CHECK)
    [event] = api.to_events(echo)
    assert event.status == "resolved"
    details = page(monitor, f"/checks/{CHECK}")
    assert "Rolling back to v1.4.1 &lt;b&gt;now&lt;/b&gt;" in details
    assert "<b>now</b>" not in details
    assert 'class="OK"' in page(monitor, "/")


def test_a_check_that_fails_again_starts_unacknowledged(
    api: LegacyMonitorApi, monitor: LegacyMonitor
):
    api.apply(action("acknowledge", 1))
    api.apply(action("resolve", 2))
    api.fire(ALERT, "checkout", AT + timedelta(hours=1))

    rows = page(monitor, "/")
    assert "CRITICAL" in rows
    assert "<td>no</td>" in rows


def test_a_silence_reaches_the_monitor_only_with_its_approval(monitor: LegacyMonitor):
    until = AT + timedelta(hours=1)
    refused = contract.legacy_monitor_api(monitor)
    refused.fire(ALERT, "checkout", AT)
    allowed = contract.legacy_monitor_api(monitor)
    allowed.approve_silence = lambda action: action.approval_id == "apr-1"

    denied = refused.apply(action("silence", 1, silence_until=until, approval_id="apr-9"))
    assert (denied.status, denied.detail) == ("failed", "the approval check failed")
    assert applied(monitor) == []

    silenced = allowed.apply(action("silence", 2, silence_until=until, approval_id="apr-1"))
    assert silenced.status == "applied"
    assert until.isoformat() in page(monitor, f"/checks/{CHECK}")
    allowed.apply(action("unsilence", 3))
    assert until.isoformat() not in page(monitor, "/")


def test_without_the_demo_environment_the_monitor_is_unavailable(monitor: LegacyMonitor):
    source = contract.legacy_monitor_api(monitor)
    source.endpoint = lambda: None

    with pytest.raises(MonitorUnavailable):
        source.fire(ALERT, "checkout", AT)
    assert monitor.sent == []
