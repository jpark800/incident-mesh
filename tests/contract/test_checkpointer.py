"""LangGraph's checkpointer interface is the workflow-state port. A paused graph must resume
from the checkpoint alone, as it would in a new process."""

from typing import Any, TypedDict

from langgraph.graph import START, StateGraph
from langgraph.types import Command, interrupt

from tests.contract.harness import CheckpointerHarness


class State(TypedDict):
    steps: list[str]
    decision: str


def build(harness: CheckpointerHarness) -> Any:
    def work(state: State) -> dict[str, Any]:
        return {"steps": [*state["steps"], "work"]}

    def wait(state: State) -> dict[str, Any]:
        return {"decision": interrupt("approve?")}

    def act(state: State) -> dict[str, Any]:
        return {"steps": [*state["steps"], f"act on {state['decision']}"]}

    graph = StateGraph(State)
    graph.add_node("work", work)
    graph.add_node("wait", wait)
    graph.add_node("act", act)
    graph.add_edge(START, "work")
    graph.add_edge("work", "wait")
    graph.add_edge("wait", "act")
    return graph.compile(checkpointer=harness.open())


def config(thread: str) -> Any:
    return {"configurable": {"thread_id": thread}}


def test_a_paused_graph_resumes_from_a_new_checkpointer(checkpointer: CheckpointerHarness):
    first = build(checkpointer)
    first.invoke({"steps": [], "decision": ""}, config("inc-1"))
    assert first.get_state(config("inc-1")).next == ("wait",)

    restarted = build(checkpointer)
    result = restarted.invoke(Command(resume="approve"), config("inc-1"))

    assert result["steps"] == ["work", "act on approve"]
    assert restarted.get_state(config("inc-1")).next == ()


def test_threads_are_kept_apart(checkpointer: CheckpointerHarness):
    graph = build(checkpointer)
    graph.invoke({"steps": [], "decision": ""}, config("inc-1"))

    assert graph.get_state(config("inc-2")).created_at is None
    assert graph.get_state(config("inc-1")).values["steps"] == ["work"]
