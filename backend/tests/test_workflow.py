from __future__ import annotations


def test_fastapi_application_imports_and_exposes_health_route():
    from bioresearch.api import app

    assert app.title == "BioResearch Agent API"
    paths = {route.path for route in app.routes}
    assert "/api/health" in paths
    assert "/api/tasks/{task_id}/events/stream" in paths
    assert "/api/tasks/{task_id}/results/table" in paths
    assert "/api/tasks/{task_id}/retry" in paths


def test_langgraph_workflow_compiles_with_expected_stages():
    from bioresearch.agents.workflow_graph import build_research_graph

    graph = build_research_graph()
    node_names = set(graph.get_graph().nodes)

    expected = {
        "supervisor",
        "planner",
        "data_qc",
        "fastq_qc",
        "approval",
        "workflow_execution",
        "biology_evidence",
        "scientific_review",
        "report",
        "fastq_not_ready",
    }
    assert expected.issubset(node_names)


def test_langchain_call_limit_middleware_is_available():
    from langchain.agents.middleware import (
        ModelCallLimitMiddleware,
        ToolCallLimitMiddleware,
    )

    model_limit = ModelCallLimitMiddleware(run_limit=6, exit_behavior="end")
    tool_limit = ToolCallLimitMiddleware(run_limit=5, exit_behavior="continue")

    assert model_limit is not None
    assert tool_limit is not None


def test_langgraph_interrupt_can_be_resumed_with_same_thread_id():
    from typing import Any, TypedDict

    from langgraph.checkpoint.memory import InMemorySaver
    from langgraph.graph import END, START, StateGraph
    from langgraph.types import Command, interrupt

    class ApprovalState(TypedDict, total=False):
        result: str

    def approval_node(_state: ApprovalState) -> dict[str, str]:
        decision: Any = interrupt({"kind": "approval"})
        return {"result": "approved" if decision.get("approved") else "rejected"}

    builder = StateGraph(ApprovalState)
    builder.add_node("approval", approval_node)
    builder.add_edge(START, "approval")
    builder.add_edge("approval", END)
    graph = builder.compile(checkpointer=InMemorySaver())

    config = {"configurable": {"thread_id": "approval-regression-test"}}
    paused = graph.invoke({}, config=config)

    assert "__interrupt__" in paused
    assert graph.get_state(config).next == ("approval",)

    resumed = graph.invoke(
        Command(resume={"approved": True}),
        config=config,
    )
    assert resumed["result"] == "approved"
