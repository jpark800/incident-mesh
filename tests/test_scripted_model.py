import json

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from incimesh.adapters.local.scripted_model import ScriptedModel
from incimesh.core.models import Diagnosis
from incimesh.core.scenario import ScriptCall
from tests.helpers import scenario

TOOLS = [
    {"type": "function", "function": {"name": n, "description": n, "parameters": {}}}
    for n in ("alertmanager__query_metrics", "search_incidents")
]


def model(*calls: ScriptCall) -> ScriptedModel:
    return ScriptedModel(
        calls=calls, diagnosis=scenario("repeat-bad-deploy-checkout").scripted_diagnosis()
    )


def test_it_makes_its_calls_in_order_then_says_it_is_done():
    bound = model(
        ScriptCall(call="query_metrics", args={"metric": "error_rate"}),
        ScriptCall(call="close_incident"),
    ).bind_tools(TOOLS)
    history = [HumanMessage("investigate")]

    first = bound.invoke(history)
    second = bound.invoke([*history, first])
    third = bound.invoke([*history, first, second])

    assert first.tool_calls[0]["name"] == "alertmanager__query_metrics"
    assert first.tool_calls[0]["args"] == {"metric": "error_rate"}
    assert second.tool_calls[0]["name"] == "close_incident"
    assert not third.tool_calls and third.content
    assert first.usage_metadata and first.usage_metadata["total_tokens"] > 0


def test_the_diagnosis_cites_the_top_search_result():
    found = ToolMessage(
        json.dumps([{"id": "inc-first", "title": "t", "text": "x"}]),
        tool_call_id="call-0",
        name="search_incidents",
    )
    answer = model().with_structured_output(Diagnosis)

    cited = Diagnosis.model_validate(answer.invoke([HumanMessage("go"), AIMessage(""), found]))
    uncited = Diagnosis.model_validate(answer.invoke([HumanMessage("go")]))

    assert cited.summary.endswith("same errors as inc-first")
    assert uncited.summary.endswith("same errors as none")


def test_without_a_scripted_diagnosis_it_gives_the_expected_one():
    expected = scenario("bad-deploy-checkout")

    diagnosis = ScriptedModel.for_scenario(expected).diagnosis

    assert diagnosis.root_cause == "bad_deploy"
    assert diagnosis.proposed_action == expected.expected.action
    assert [e.summary for e in diagnosis.evidence] == list(expected.expected.evidence)
