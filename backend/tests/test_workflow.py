from __future__ import annotations


def test_fastapi_application_imports_and_exposes_health_route():
    from bioresearch.api import app

    assert app.title == "BioResearch Agent API"
    paths = {route.path for route in app.routes}
    assert "/api/health" in paths
    assert "/api/tasks/{task_id}/events/stream" in paths
    assert "/api/tasks/{task_id}/results/table" in paths


def test_langgraph_workflow_compiles_with_expected_stages():
    from bioresearch.agents.workflow_graph import build_research_graph

    graph = build_research_graph()
    node_names = set(graph.get_graph().nodes)

    expected = {
        "supervisor",
        "planner",
        "data_qc",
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
