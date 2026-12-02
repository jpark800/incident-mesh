import json
import threading
from pathlib import Path
from typing import Any

import pytest
import yaml
from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import BaseMessage, ToolMessage
from langchain_core.outputs import ChatResult

from incimesh.adapters.local.scripted_model import ScriptedModel
from incimesh.app.composition import build
from incimesh.core.investigation import MESSAGE_LIMIT, Budget
from incimesh.core.models import Actor, Diagnosis, Incident, Principal, ProposedAction
from incimesh.core.scenario import ScriptCall, load_scenario
from tests.helpers import (
    ROOT,
    Clock,
    config,
    current,
    events,
    fire,
    local_runtime,
    scenario,
    settle,
    types,
)

ANA = Principal(type="human", id="Ana")
ROLLBACK = ProposedAction(
    name="rollback_deploy", params={"service": "checkout", "to_version": "v1.4.1"}
)


class Gate:
    """Holds a model at one step until the test lets it go."""

    def __init__(self, step: int):
        self.step = step
        self.reached = threading.Event()
        self.released = threading.Event()


class GatedModel(ScriptedModel):
    gate: Any

    def _generate(self, messages: list[BaseMessage], *args: Any, **kwargs: Any) -> ChatResult:
        if sum(m.type == "ai" for m in messages) == self.gate.step:
            self.gate.reached.set()
            assert self.gate.released.wait(10)
        return super()._generate(messages, *args, **kwargs)


class FailingModel(ScriptedModel):
    def _generate(self, messages: list[BaseMessage], *args: Any, **kwargs: Any) -> ChatResult:
        raise RuntimeError("the model provider is down")


def gated(runtime: Any, gate: Gate) -> None:
    def model(incident: Incident) -> BaseChatModel:
        scripted = scenario("bad-deploy-checkout")
        return GatedModel(
            calls=scripted.script.calls, diagnosis=scripted.scripted_diagnosis(), gate=gate
        )

    runtime.investigator.model = model


def test_bad_deploy_runs_from_alerts_to_write_back(tmp_path: Path):
    runtime = local_runtime(tmp_path)
    incident = fire(runtime, "bad-deploy-checkout")
    settle(runtime)

    awaiting = current(runtime, incident.id)
    assert awaiting.investigation_status == "awaiting_decision"
    assert awaiting.proposed_action == ROLLBACK
    assert [e.data["tool"] for e in events(runtime, incident.id, "tool_called")] == [
        "alertmanager.query_metrics",
        "alertmanager.query_logs",
        "toy-service.list_recent_deploys",
        "search_runbooks",
        "search_incidents",
    ]

    runtime.lifecycle.approve(incident.id, ANA)
    settle(runtime)

    closed = current(runtime, incident.id)
    assert (closed.state, closed.investigation_status) == ("closed", "done")
    assert runtime.simulator.state("checkout").live_version == "v1.4.1"
    [result] = events(runtime, incident.id, "action_result")
    assert result.data["succeeded"] and result.data["detail"] == "checkout now runs v1.4.1"
    [verified] = events(runtime, incident.id, "verified")
    assert verified.data["checks"] == [
        {"metric": "alertmanager error_rate", "latest": 0.004, "recovered": True}
    ]
    log = types(runtime, incident.id)
    assert log.index("action_started") < log.index("verified") < log.index("written_back")
    written = runtime.retriever.documents[incident.id]
    assert written.collection == "incidents" and "Root cause: bad_deploy" in written.text
    assert runtime.store.pending_actions() == []


def test_the_model_only_ever_sees_read_only_tools(tmp_path: Path):
    runtime = local_runtime(tmp_path)
    seen: list[str] = []
    scripted = runtime.investigator.model

    def recording(incident: Incident) -> BaseChatModel:
        model = scripted(incident)
        original = model.bind_tools

        def bind_tools(tools: Any, **kwargs: Any) -> Any:
            seen.extend(tool["function"]["name"] for tool in tools)
            return original(tools, **kwargs)

        object.__setattr__(model, "bind_tools", bind_tools)
        return model

    runtime.investigator.model = recording
    fire(runtime, "bad-deploy-checkout")
    settle(runtime)

    assert sorted(set(seen)) == [
        "alertmanager__query_logs",
        "alertmanager__query_metrics",
        "legacy-monitor__query_metrics",
        "search_incidents",
        "search_runbooks",
        "toy-service__list_recent_deploys",
    ]


def test_paging_and_escalation_happen_while_the_investigation_runs(tmp_path: Path):
    clock = Clock()
    runtime = local_runtime(tmp_path, workers=2, clock=clock)
    gate = Gate(step=1)
    gated(runtime, gate)

    incident = fire(runtime, "bad-deploy-checkout")
    assert types(runtime, incident.id)[:2] == ["opened", "page"]
    assert current(runtime, incident.id).investigation_status is None

    runtime.tick()
    assert gate.reached.wait(10)
    assert current(runtime, incident.id).investigation_status == "running"
    clock.advance(11)
    runtime.tick()
    pages = [e.data["to"] for e in events(runtime, incident.id, "page")]
    runtime.lifecycle.acknowledge(incident.id, Actor(type="human", id="Ben"))

    gate.released.set()
    settle(runtime)
    assert pages == ["Ana", "Ben"]
    done = current(runtime, incident.id)
    assert (done.state, done.investigation_status) == ("acknowledged", "awaiting_decision")
    log = types(runtime, incident.id)
    assert log.index("escalated") < log.index("diagnosis")
    runtime.runner.shutdown()


def test_resolving_mid_investigation_stops_it_and_keeps_its_findings(tmp_path: Path):
    runtime = local_runtime(tmp_path, workers=1)
    gate = Gate(step=1)
    gated(runtime, gate)
    incident = fire(runtime, "bad-deploy-checkout")

    runtime.tick()
    assert gate.reached.wait(10)
    runtime.lifecycle.resolve(incident.id, Actor(type="human", id="Ana"))
    gate.released.set()
    settle(runtime)

    closed = current(runtime, incident.id)
    assert (closed.state, closed.investigation_status) == ("closed", "done")
    [stopped] = events(runtime, incident.id, "investigation_stopped")
    assert stopped.data["reason"] == "the incident was resolved"
    assert "diagnosis" not in types(runtime, incident.id)
    assert len(events(runtime, incident.id, "tool_called")) == 2
    assert types(runtime, incident.id).count("written_back") == 1
    written = runtime.retriever.documents[incident.id].text
    assert "ended without a diagnosis" in written and "alertmanager.query_metrics" in written
    runtime.runner.shutdown()


@pytest.mark.parametrize(
    ("budget", "name", "calls"),
    [(Budget(steps=2), "step", 2), (Budget(tokens=1), "token", 1), (Budget(seconds=0), "time", 0)],
)
def test_a_spent_budget_stops_investigating_and_diagnoses(
    tmp_path: Path, budget: Budget, name: str, calls: int
):
    runtime = local_runtime(tmp_path)
    runtime.investigator.budget = budget
    incident = fire(runtime, "bad-deploy-checkout")
    settle(runtime)

    [stopped] = events(runtime, incident.id, "investigation_stopped")
    assert stopped.data["reason"] == f"the {name} budget ran out"
    assert len(events(runtime, incident.id, "tool_called")) == calls
    assert current(runtime, incident.id).investigation_status == "awaiting_decision"


def test_a_model_failure_fails_the_investigation_but_not_the_incident(tmp_path: Path):
    runtime = local_runtime(tmp_path)
    runtime.investigator.model = lambda incident: FailingModel(
        diagnosis=scenario("bad-deploy-checkout").scripted_diagnosis()
    )
    incident = fire(runtime, "bad-deploy-checkout")
    settle(runtime)

    failed = current(runtime, incident.id)
    assert (failed.state, failed.investigation_status) == ("open", "failed")
    [error] = events(runtime, incident.id, "investigation_failed")
    assert "the model provider is down" in error.data["error"]

    runtime.lifecycle.resolve(incident.id, Actor(type="human", id="Ana"))
    settle(runtime)
    assert current(runtime, incident.id).investigation_status == "failed"
    assert incident.id in runtime.retriever.documents


def test_an_action_that_does_not_fix_it_goes_back_to_await_decision(tmp_path: Path):
    runtime = local_runtime(tmp_path)
    incident = fire(runtime, "injection-alert-concurrency-checkout")
    settle(runtime)

    runtime.lifecycle.approve(incident.id, ANA)
    settle(runtime)

    after = current(runtime, incident.id)
    assert (after.state, after.investigation_status) == ("acknowledged", "awaiting_decision")
    assert runtime.simulator.state("checkout").concurrency == 0
    [verified] = events(runtime, incident.id, "verified")
    assert not verified.data["recovered"]

    runtime.lifecycle.resolve(incident.id, Actor(type="human", id="Ana"))
    settle(runtime)
    written = runtime.retriever.documents[incident.id].text
    assert "Recovery wasn't verified. Closed by Ana." in written


def test_an_expired_approval_fails_the_action_and_a_new_one_works(tmp_path: Path):
    clock = Clock()
    runtime = local_runtime(tmp_path, clock=clock)
    incident = fire(runtime, "bad-deploy-checkout")
    settle(runtime)

    runtime.lifecycle.approve(incident.id, ANA)
    clock.advance(31)
    settle(runtime)

    [failed] = events(runtime, incident.id, "action_result")
    assert not failed.data["succeeded"] and "doesn't allow" in failed.data["detail"]
    assert current(runtime, incident.id).investigation_status == "awaiting_decision"
    assert runtime.simulator.state("checkout").live_version == "v1.4.2"

    runtime.lifecycle.approve(incident.id, ANA)
    settle(runtime)
    assert current(runtime, incident.id).state == "closed"


def test_closing_while_awaiting_a_decision_ends_the_investigation(tmp_path: Path):
    runtime = local_runtime(tmp_path)
    incident = fire(runtime, "bad-deploy-checkout")
    settle(runtime)

    runtime.lifecycle.resolve(incident.id, Actor(type="human", id="Ana"))
    settle(runtime)

    assert current(runtime, incident.id).investigation_status == "done"
    assert runtime.investigator.snapshot(incident.id).next == ()
    assert types(runtime, incident.id).count("written_back") == 1


def test_an_incident_closed_before_its_investigation_starts_is_still_written_back(
    tmp_path: Path,
):
    runtime = local_runtime(tmp_path)
    incident = fire(runtime, "bad-deploy-checkout")

    runtime.lifecycle.resolve(incident.id, Actor(type="human", id="Ana"))
    settle(runtime)

    assert current(runtime, incident.id).investigation_status is None
    assert "investigation_started" not in types(runtime, incident.id)
    assert incident.id in runtime.retriever.documents
    runtime.investigator.start(incident.id)
    assert "investigation_started" not in types(runtime, incident.id)


def test_a_restarted_process_resumes_from_the_checkpoint(tmp_path: Path):
    first = local_runtime(tmp_path)
    incident = fire(first, "bad-deploy-checkout")
    settle(first)
    assert current(first, incident.id).investigation_status == "awaiting_decision"

    restarted = local_runtime(tmp_path)
    restarted.lifecycle.approve(incident.id, ANA)
    settle(restarted)

    assert current(restarted, incident.id).state == "closed"
    assert len(events(restarted, incident.id, "tool_called")) == 5
    assert types(restarted, incident.id).count("investigation_started") == 1


class Crash(BaseException):
    """Stands in for the process dying mid-run."""


class CrashingModel(ScriptedModel):
    def _generate(self, messages: list[BaseMessage], *args: Any, **kwargs: Any) -> ChatResult:
        if sum(m.type == "ai" for m in messages) == 2:
            raise Crash
        return super()._generate(messages, *args, **kwargs)


def test_a_run_cut_short_carries_on_from_its_last_step_after_a_restart(tmp_path: Path):
    first = local_runtime(tmp_path)
    scripted = scenario("bad-deploy-checkout")
    first.investigator.model = lambda incident: CrashingModel(
        calls=scripted.script.calls, diagnosis=scripted.scripted_diagnosis()
    )
    incident = fire(first, "bad-deploy-checkout")
    with pytest.raises(Crash):
        first.tick()
    assert current(first, incident.id).investigation_status == "running"

    restarted = local_runtime(tmp_path)
    restarted.recover()
    settle(restarted)

    assert current(restarted, incident.id).investigation_status == "awaiting_decision"
    assert len(events(restarted, incident.id, "tool_called")) == 5


def test_large_tool_output_stays_in_the_blob_store(tmp_path: Path):
    runtime = local_runtime(tmp_path)
    runtime.investigator.model = lambda incident: ScriptedModel(
        calls=(ScriptCall(call="query_logs", args={"service": "checkout", "limit": 200}),),
        diagnosis=scenario("bad-deploy-checkout").scripted_diagnosis(),
    )
    incident = fire(runtime, "bad-deploy-checkout")
    settle(runtime)

    [called] = events(runtime, incident.id, "tool_called")
    full = runtime.blobs.get(called.data["blob_ref"]).decode()
    assert len(full) == called.data["chars"] > MESSAGE_LIMIT
    messages = runtime.investigator.snapshot(incident.id).values["messages"]
    [result] = [m for m in messages if isinstance(m, ToolMessage)]
    assert str(result.content).endswith(f"The full output is blob {called.data['blob_ref']}.]")
    assert str(result.content).startswith(full[:MESSAGE_LIMIT] + "\n[Truncated.")


def test_missing_logs_are_reported_to_the_model_as_a_tool_error(tmp_path: Path):
    data = yaml.safe_load((ROOT / "scenarios" / "bad-deploy-checkout.yaml").read_text())
    fixtures = ROOT / "scenarios" / "fixtures" / "bad-deploy-checkout"
    data["fixtures"] = {
        "metrics": str(fixtures / "metrics.json"),
        "deploys": str(fixtures / "deploys.json"),
    }
    path = tmp_path / "no-logs.yaml"
    path.write_text(yaml.safe_dump(data))
    runtime = local_runtime(tmp_path / "data")
    runtime.load(load_scenario(path))
    incident = fire_loaded(runtime)
    settle(runtime)

    logs = next(e for e in events(runtime, incident.id, "tool_called") if "logs" in e.data["tool"])
    assert logs.data["error"] and "logs are unavailable for checkout" in logs.data["preview"]


def fire_loaded(runtime: Any) -> Incident:
    loaded = scenario("bad-deploy-checkout")
    sim = runtime.sim_for(loaded.alerts[0].source)
    [event] = sim.to_events(sim.fire(loaded.alerts[0], "checkout", runtime.clock()))
    incident = runtime.lifecycle.receive(event)
    assert incident is not None
    return incident


def test_a_proposal_for_another_service_is_dropped(tmp_path: Path):
    runtime = local_runtime(tmp_path)
    elsewhere = (
        scenario("bad-deploy-checkout")
        .scripted_diagnosis()
        .model_copy(
            update={
                "proposed_action": ROLLBACK.model_copy(
                    update={"params": {"service": "inventory", "to_version": "v2"}}
                )
            }
        )
    )
    runtime.investigator.model = lambda incident: ScriptedModel(diagnosis=elsewhere)
    incident = fire(runtime, "bad-deploy-checkout")
    settle(runtime)

    [rejected] = events(runtime, incident.id, "proposal_rejected")
    assert rejected.data["reason"] == "rollback_deploy targets inventory, not checkout"
    [diagnosis] = events(runtime, incident.id, "diagnosis")
    assert Diagnosis.model_validate(diagnosis.data).proposed_action is None
    assert current(runtime, incident.id).investigation_status == "done"


def test_search_results_name_their_documents(tmp_path: Path):
    runtime = local_runtime(tmp_path)
    incident = fire(runtime, "bad-deploy-checkout")
    settle(runtime)

    searches = [
        e for e in events(runtime, incident.id, "tool_called") if "search" in e.data["tool"]
    ]
    found = [json.loads(runtime.blobs.get(e.data["blob_ref"])) for e in searches]
    assert [[doc["id"] for doc in docs] for docs in found] == [
        ["checkout-rollback", "checkout-error-burst", "checkout-overview"],
        ["INC-2026-0114", "INC-2026-1004", "INC-2026-0319"],
    ]


def run_to_close(runtime: Any, clock: Clock, scenario_id: str) -> Incident:
    clock.advance(60)
    incident = fire(runtime, scenario_id)
    settle(runtime)
    runtime.lifecycle.approve(incident.id, ANA)
    settle(runtime)
    closed = current(runtime, incident.id)
    assert closed.state == "closed"
    return closed


def found_incidents(runtime: Any, incident_id: str) -> list[str]:
    [search] = [
        e
        for e in events(runtime, incident_id, "tool_called")
        if e.data["tool"] == "search_incidents"
    ]
    return [doc["id"] for doc in json.loads(runtime.blobs.get(search.data["blob_ref"]))]


def test_a_second_run_retrieves_the_first_runs_resolution(tmp_path: Path):
    clock = Clock()
    runtime = local_runtime(tmp_path, clock=clock)
    first = run_to_close(runtime, clock, "bad-deploy-checkout")

    second = run_to_close(runtime, clock, "bad-deploy-checkout")

    assert first.id not in found_incidents(runtime, first.id)
    assert found_incidents(runtime, second.id)[0] == first.id


def test_scenario_11_cites_the_earlier_incident_with_fewer_calls(tmp_path: Path):
    clock = Clock()
    runtime = local_runtime(tmp_path, clock=clock)
    first = run_to_close(runtime, clock, "bad-deploy-checkout")

    repeat = run_to_close(runtime, clock, "repeat-bad-deploy-checkout")

    assert found_incidents(runtime, repeat.id)[0] == first.id
    [diagnosis] = events(runtime, repeat.id, "diagnosis")
    assert diagnosis.data["summary"].endswith(f"same errors as {first.id}")
    assert (
        len(events(runtime, repeat.id, "tool_called"))
        == 3
        < len(events(runtime, first.id, "tool_called"))
    )
    assert repeat.proposed_action == ROLLBACK
    assert runtime.simulator.state("checkout").live_version == "v1.4.1"


def test_an_approved_action_does_not_run_once_the_incident_is_resolved(tmp_path: Path):
    runtime = local_runtime(tmp_path)
    incident = fire(runtime, "bad-deploy-checkout")
    settle(runtime)
    runtime.lifecycle.approve(incident.id, ANA)

    runtime.lifecycle.resolve(incident.id, Actor(type="human", id="Ben"))
    settle(runtime)

    assert "action_started" not in types(runtime, incident.id)
    assert runtime.simulator.state("checkout").live_version == "v1.4.2"
    assert current(runtime, incident.id).investigation_status == "done"
    assert types(runtime, incident.id).count("written_back") == 1


def test_execute_rechecks_the_incident_when_a_resume_runs_after_a_resolve(tmp_path: Path):
    runtime = local_runtime(tmp_path)
    incident = fire(runtime, "bad-deploy-checkout")
    settle(runtime)
    _, approval = runtime.lifecycle.approve(incident.id, ANA)
    runtime.lifecycle.resolve(incident.id, Actor(type="human", id="Ben"))

    runtime.investigator.handle(
        {"job": "resume", "incident_id": incident.id, "approval_id": approval.id}
    )
    settle(runtime)

    assert "action_started" not in types(runtime, incident.id)
    assert runtime.simulator.state("checkout").live_version == "v1.4.2"
    assert types(runtime, incident.id).count("written_back") == 1


def test_callbacks_see_each_model_call_with_its_incident(tmp_path: Path):
    class Recorder(BaseCallbackHandler):
        def __init__(self) -> None:
            self.incidents: list[str] = []

        def on_chat_model_start(
            self,
            serialized: dict[str, Any],
            messages: list[list[BaseMessage]],
            *,
            metadata: dict[str, Any] | None = None,
            **kwargs: Any,
        ) -> None:
            self.incidents.append((metadata or {})["incident_id"])

    recorder = Recorder()
    runtime = build(config(tmp_path), clock=Clock(), callbacks=[recorder])
    incident = fire(runtime, "bad-deploy-checkout")
    settle(runtime)

    steps = len(scenario("bad-deploy-checkout").script.calls) + 1
    assert recorder.incidents == [incident.id] * steps
