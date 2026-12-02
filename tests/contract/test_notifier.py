from datetime import UTC, datetime

from incimesh.core.models import AlertRef, Incident, RosterEntry
from tests.contract.harness import NotifierHarness

INCIDENT = Incident(
    id="inc-1",
    service="checkout",
    alert_type="error_rate",
    title="checkout error_rate above 0.05",
    alerts=(AlertRef(source="legacy-monitor", source_alert_id="chk-1", status="firing"),),
    opened_at=datetime(2026, 11, 24, 14, 5, tzinfo=UTC),
)


def test_pages_reach_the_person(notifier: NotifierHarness):
    notifier.notifier.page(INCIDENT, RosterEntry(name="Ana", slack_id="U1"))
    notifier.notifier.incident_changed(INCIDENT.model_copy(update={"state": "acknowledged"}))

    assert notifier.pages() == [("inc-1", "Ana")]


def test_a_page_reaches_the_inbox_with_nobody_on_the_roster(notifier: NotifierHarness):
    notifier.notifier.page(INCIDENT, None)

    assert notifier.pages() == [("inc-1", None)]
