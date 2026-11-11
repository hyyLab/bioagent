"""FastAPI endpoints + full LangGraph checkpoint/resume + end-to-end Path B."""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from backend.agents.graph import get_runtime
from backend.api.main import app
from backend.db.models import AgentEvent, AnalysisResult, Report, ResearchTask
from backend.services.tasks import build_task_state, worker
from tests.conftest import DATA, register_dataset


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(worker, "start", lambda: None)
    monkeypatch.setattr(worker, "recover", lambda: None)
    monkeypatch.setattr("backend.api.main.enqueue", lambda *a, **kw: "q_test")
    with TestClient(app) as c:
        yield c


def test_api_project_dataset_task_crud(client):
    cfg = client.get("/api/config").json()
    assert cfg["tool_count"] >= 39
    assert cfg["llm_verified"] is False
    assert cfg["galaxy_workflow_status"] == "CONFIG_REQUIRED"

    p = client.post("/api/projects", json={
        "name": "API test project", "description": "", "organism": "Homo sapiens"}).json()
    assert p["id"]
    with (DATA / "raw_counts.csv").open("rb") as fh:
        up = client.post(f"/api/projects/{p['id']}/datasets",
                         files={"file": ("raw_counts.csv", fh, "text/csv")},
                         data={"kind": "COUNT_MATRIX"})
    assert up.status_code == 200, up.text
    ds = up.json()
    assert ds["kind"] == "COUNT_MATRIX" and len(ds["sha256"]) == 64
    assert client.get(f"/api/datasets/{ds['id']}").json()["file_name"] == "raw_counts.csv"

    with (DATA / "executable.exe").open("wb") as _:
        pass
    with (DATA / "executable.exe").open("rb") as fh:
        bad = client.post(f"/api/projects/{p['id']}/datasets",
                          files={"file": ("evil.exe", fh, "application/octet-stream")},
                          data={"kind": "OTHER"})
    assert bad.status_code == 400
    (DATA / "executable.exe").unlink(missing_ok=True)

    t = client.post("/api/tasks", json={
        "project_id": p["id"], "research_question": "Compare treated and control RNA-seq samples.",
        "analysis_config": {"declared_data_type": "raw_counts",
                            "user_confirmed_raw_counts": True}}).json()
    assert t["task_status"] == "queued"
    detail = client.get(f"/api/tasks/{t['id']}").json()
    assert detail["research_question"].startswith("Compare")
    assert "checkpoint" in detail
    assert client.get(f"/api/tasks/{t['id']}/events").json() == []
    assert client.get(f"/api/tasks/{t['id']}/agents").json()["agents"]
    assert client.get(f"/api/tasks/{t['id']}/results").json()["artifacts"] == []
    assert client.get(f"/api/tasks/{t['id']}/evidence").json()["n_records"] == 0
    assert client.get(f"/api/tasks/{t['id']}/report").json()["files"] == []
    assert client.get("/api/dashboard").json()["n_projects"] >= 1
    assert client.get(f"/api/projects/{p['id']}").json()["datasets"]
    dl = client.get(f"/api/tasks/{t['id']}/files/{ds['storage_path']}")
    assert dl.status_code == 200
    assert client.get(f"/api/tasks/{t['id']}/files/../../Windows/win.ini").status_code in (400, 403, 404)
    client.delete(f"/api/projects/{p['id']}")


@pytest.mark.slow
def test_end_to_end_path_b_with_checkpoint_and_approval(ctx):
    """Count Matrix -> QC -> PyDESeq2 -> enrichment -> PubMed RAG -> review -> report.

    External services are called for real; if they fail, the workflow records
    the failure and still produces an honest report (no fabricated evidence).
    """
    register_dataset(ctx, DATA / "raw_counts.csv")
    register_dataset(ctx, DATA / "metadata.csv", "METADATA")
    task = ctx.db.get(ResearchTask, ctx.task_id)
    task.analysis_config = {
        "declared_data_type": "raw_counts", "user_confirmed_raw_counts": True,
        "padj_threshold": 0.05, "log2fc_threshold": 1.0,
    }
    task.research_question = (
        "我想研究某种药物对人类细胞基因表达的影响。我已经准备好了 RNA-seq 数据，"
        "请比较处理组和对照组的差异表达基因，分析受到影响的主要生物学通路，并检索相关文献，"
        "帮助我判断这些结果是否有生物学意义。")
    ctx.db.commit()
    state = build_task_state(ctx.db, task)

    runtime = get_runtime()
    first = runtime.start(ctx.task_id, state)
    snap = runtime.snapshot(ctx.task_id)
    assert "human_approval" in tuple(snap.next or ()), \
        "LangGraph must pause for human plan confirmation"
    assert snap.values["research_plan"]["research_goal"]
    assert snap.values["research_plan"]["organism"] == "Homo sapiens"
    assert snap.values["qc_report"]["status"] in ("passed", "warnings")
    assert (ctx.storage.absolute(snap.values["qc_artifact"])).is_file()

    final = runtime.resume(ctx.task_id, {"approval_status": "approved"})
    assert tuple(runtime.snapshot(ctx.task_id).next or ()) == (), "Workflow should reach END"
    assert final.get("report_path"), "A report must be produced"

    md = ctx.storage.absolute(final["report_path"])
    assert md.is_file() and md.stat().st_size > 1000
    text = md.read_text(encoding="utf-8")
    assert "PyDESeq2" in text and "NOT R" in text
    assert "Limitations" in text

    files = ctx.db.query(Report).filter(Report.task_id == ctx.task_id).all()
    assert {r.report_type for r in files} >= {"markdown", "html"}
    artifacts = ctx.db.query(AnalysisResult).filter(AnalysisResult.task_id == ctx.task_id).all()
    kinds = {a.result_type for a in artifacts}
    for required in ("analysis_metadata", "significant_genes", "deseq2_results",
                     "normalized_counts", "qc_report", "plot_volcano_plot"):
        assert required in kinds, f"missing artifact {required}: {sorted(kinds)}"
    meta = ctx.storage.read_json(ctx.storage.absolute(final["analysis_metadata_artifact"]), {})
    assert meta["status"] == "success"
    assert meta["summary"]["n_significant"] > 0

    events = ctx.db.query(AgentEvent).filter(AgentEvent.task_id == ctx.task_id).all()
    kinds = {e.event_type for e in events}
    assert {"agent_start", "tool_call", "tool_result", "observation",
            "agent_handoff", "human_approval", "agent_completed"} <= kinds
    assert any(e.tool_name == "run_pydeseq2" for e in events)
    assert any(e.event_type == "observation" and e.tool_name == "run_pydeseq2" for e in events)
    assert all(e.input_summary is not None and e.output_summary is not None for e in events)
    assert len(final.get("execution_errors", [])) == 0, final.get("execution_errors")
