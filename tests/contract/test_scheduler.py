from datetime import UTC, datetime, timedelta

from tests.contract.harness import SchedulerHarness

NOW = datetime(2026, 11, 24, 14, 5, tzinfo=UTC)


def test_a_job_runs_once_when_due(scheduler: SchedulerHarness):
    scheduler.scheduler.schedule("esc-1", NOW + timedelta(minutes=10), {"incident_id": "inc-1"})

    assert scheduler.run_due(NOW + timedelta(minutes=9)) == []
    assert scheduler.run_due(NOW + timedelta(minutes=10)) == [{"incident_id": "inc-1"}]
    assert scheduler.run_due(NOW + timedelta(minutes=20)) == []


def test_cancel_and_replace(scheduler: SchedulerHarness):
    scheduler.scheduler.schedule("esc-1", NOW, {"step": "1"})
    scheduler.scheduler.schedule("esc-1", NOW, {"step": "2"})
    scheduler.scheduler.schedule("esc-2", NOW, {"step": "3"})
    scheduler.scheduler.cancel("esc-2")
    scheduler.scheduler.cancel("unknown")

    assert scheduler.run_due(NOW) == [{"step": "2"}]
