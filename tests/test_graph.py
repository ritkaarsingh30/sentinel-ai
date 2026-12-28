"""The agent graph on mock data (what scripts/test_local.py runs), with no AWS and no Groq."""

import pytest
from langgraph.checkpoint.memory import MemorySaver
from langgraph.types import Command

from agents.graph import build_graph, make_initial_state


def start_incident():
    graph = build_graph(checkpointer=MemorySaver())
    state = make_initial_state(
        alarm_name="HighErrorRate-orders-api-prod",
        alarm_description="Lambda error rate exceeded 5%",
        log_group="/aws/lambda/orders-api-prod",
        metric_name="Errors",
        region="us-east-1",
        start_time="2026-05-07T02:00:00Z",
        end_time="2026-05-07T02:20:00Z",
    )
    config = {"configurable": {"thread_id": state["incident_id"]}}
    result = graph.invoke(state, config)
    return graph, config, result


@pytest.mark.parametrize("supervisor_choice", ["metrics_agent", "root_cause_agent"])
def test_graph_pauses_for_human_approval(fake_llm, supervisor_choice):
    fake_llm.supervisor_choice = supervisor_choice
    graph, config, result = start_incident()

    # The run stops at the approval step, with a root cause and a plan ready
    assert graph.get_state(config).next == ("human_approval",)
    assert result["root_cause"]
    assert len(result["remediation_steps"]) == 2
    assert not result["incident_report"]

    # The supervisor's one LLM decision: run metrics_agent or skip it
    assert bool(result["metrics_findings"]) == (supervisor_choice == "metrics_agent")


def test_approve_writes_the_report(fake_llm):
    graph, config, _ = start_incident()
    final = graph.invoke(Command(resume=True), config)

    assert final["human_approved"] is True
    assert final["incident_report"]["title"] == "Pool exhausted"
    assert graph.get_state(config).next == ()  # finished


def test_decline_ends_without_a_report(fake_llm):
    graph, config, _ = start_incident()
    final = graph.invoke(Command(resume=False), config)

    assert final["human_approved"] is False
    assert not final["incident_report"]
    assert graph.get_state(config).next == ()
