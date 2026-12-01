from tests.contract.harness import IntakeHarness


def test_intake_turns_payloads_into_alert_events(intake: IntakeHarness):
    [firing] = intake.adapter.to_events(intake.firing)
    [resolved] = intake.adapter.to_events(intake.resolved)

    assert firing.source == resolved.source == intake.adapter.source_id
    assert (firing.status, resolved.status) == ("firing", "resolved")
    assert firing.source_alert_id == resolved.source_alert_id
    assert (firing.service, firing.alert_type) == ("checkout", "error_rate")
