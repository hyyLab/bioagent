"""BioResearch Agent REST API (FastAPI).

Long-running analyses are executed by a durable background worker; ordinary
endpoints never block waiting for Galaxy or PyDESeq2.
"""
from __future__ import annotations

import json
import shutil
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, File, Form, HTTPException, Query, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from backend.agents.constants import AGENTS
from backend.agents.graph import get_runtime
from backend.config import PROJECT_ROOT, get_settings
from backend.db.database import SessionLocal
from backend.db.models import (
    AgentEvent, AnalysisResult, Approval, Dataset, EvidenceRecord, PipelineRun,
    Project, RemoteTransfer, Report, ResearchTask,
)
from backend.db.models import new_id, utcnow
from backend.events import redact
from backend.services.tasks import (
    InvalidTaskInterruptState, authorize_upload, cancel_task, configure_runtime,
    decide_approval, enqueue, provide_input, worker,
)
from backend.storage import safe_component, storage
from backend.tools.registry import registry

ALLOWED_UPLOAD_EXT = {".csv", ".tsv", ".txt", ".tab", ".json", ".fastq", ".fq", ".gz"}
ALLOWED_KINDS = {"COUNT_MATRIX", "METADATA", "SAMPLESHEET", "FASTQ", "OTHER"}


@asynccontextmanager
async def lifespan(_: FastAPI):
    configure_runtime()
    yield
    worker.stop()


app = FastAPI(title="BioResearch Agent", version="0.1.0", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware, allow_origins=get_settings().cors_origins, allow_credentials=True,
    allow_methods=["*"], allow_headers=["*"],
)


# ---------------------------------------------------------------------------
# Request models
# ---------------------------------------------------------------------------
class ProjectCreate(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    description: str = ""
    organism: str = ""


class TaskCreate(BaseModel):
    project_id: str
    research_question: str = Field(min_length=5, max_length=20000)
    task_name: str = ""
    analysis_config: dict[str, Any] = Field(default_factory=dict)


class DecisionRequest(BaseModel):
    note: str = ""
    overrides: dict[str, Any] = Field(default_factory=dict)


class InputRequest(BaseModel):
    answers: dict[str, Any] = Field(default_factory=dict)


class UploadAuthRequest(BaseModel):
    confirm: bool = False
    note: str = ""


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def _get_task(db: Session, task_id: str) -> ResearchTask:
    task = db.get(ResearchTask, task_id)
    if task is None:
        raise HTTPException(404, f"Task {task_id} not found")
    return task


def _task_dir(task: ResearchTask) -> Path:
    return storage.task_dir(task.project_id, task.id)


def _event_dict(e: AgentEvent) -> dict[str, Any]:
    return {
        "id": e.id, "task_id": e.task_id, "agent_name": e.agent_name,
        "event_type": e.event_type, "tool_name": e.tool_name,
        "input_summary": e.input_summary, "output_summary": e.output_summary,
        "status": e.status, "duration_ms": e.duration_ms,
        "timestamp": e.created_at.isoformat() + "Z" if e.created_at else "",
    }


def _checkpoint_summary(task_id: str) -> dict[str, Any]:
    try:
        snap = get_runtime().snapshot(task_id)
        values = dict(snap.values or {})
        return {"next_nodes": list(snap.next or ()),
                "current_agent": values.get("current_agent"),
                "current_stage": values.get("current_stage"),
                "pipeline_status": values.get("pipeline_status"),
                "approval_status": values.get("approval_status"),
                "report_path": values.get("report_path"),
                "research_plan": values.get("research_plan"),
                "analysis_results": values.get("analysis_results"),
                "review_result": values.get("review_result"),
                "candidate_genes": values.get("candidate_genes", []),
                "pathways": values.get("pathways", []),
                "literature_evidence": values.get("literature_evidence", {}),
                "execution_errors": values.get("execution_errors", [])[-10:],
                "n_agent_events": len(values.get("agent_events", [])),
                "n_tool_observations": len(values.get("tool_observations", []))}
    except Exception as exc:  # noqa: BLE001
        return {"error": f"checkpoint unavailable: {type(exc).__name__}: {exc}"}


# ---------------------------------------------------------------------------
# System / config
# ---------------------------------------------------------------------------
@app.get("/api/health")
def health() -> dict[str, Any]:
    return {"status": "ok", "version": "0.1.0", "worker_alive": bool(worker._thread and worker._thread.is_alive())}


@app.get("/api/config")
def config() -> dict[str, Any]:
    s = get_settings()
    return {**s.public_dict(),
            "agent_count": len(AGENTS),
            "tool_count": len(registry.all_specs()),
            "llm_verified": s.llm_configured,
            "galaxy_workflow_status": "CONFIG_REQUIRED" if not s.galaxy_configured else "configured_unverified",
            "platform": "windows-native-compatible"}


@app.get("/api/dashboard")
def dashboard() -> dict[str, Any]:
    with SessionLocal() as db:
        projects = db.query(Project).count()
        tasks = db.query(ResearchTask).all()
        running = [t for t in tasks if t.task_status in ("queued", "running")]
        completed = [t for t in tasks if t.task_status == "completed"]
        recent = [{
            "id": t.id, "task_name": t.task_name, "research_question": t.research_question,
            "task_status": t.task_status, "current_stage": t.current_stage,
            "project_id": t.project_id, "created_at": t.created_at.isoformat() if t.created_at else "",
        } for t in sorted(tasks, key=lambda x: x.created_at, reverse=True)[:8]]
        agents = {}
        for a in AGENTS:
            last = (db.query(AgentEvent).filter(AgentEvent.agent_name == a)
                    .order_by(AgentEvent.id.desc()).first())
            agents[a] = {"last_status": last.status if last else "idle",
                         "last_event": last.event_type if last else "",
                         "last_seen": last.created_at.isoformat() if last and last.created_at else ""}
        return {"n_projects": projects, "n_tasks": len(tasks), "n_running": len(running),
                "n_completed": len(completed), "recent_tasks": recent, "agent_status": agents}


# ---------------------------------------------------------------------------
# Projects
# ---------------------------------------------------------------------------
@app.post("/api/projects")
def create_project(body: ProjectCreate) -> dict[str, Any]:
    with SessionLocal() as db:
        p = Project(name=body.name, description=body.description, organism=body.organism)
        db.add(p)
        db.commit()
        storage.project_dir(p.id).mkdir(parents=True, exist_ok=True)
        return {"id": p.id, "name": p.name, "description": p.description,
                "organism": p.organism, "created_at": p.created_at.isoformat()}


@app.get("/api/projects")
def list_projects() -> list[dict[str, Any]]:
    with SessionLocal() as db:
        return [{"id": p.id, "name": p.name, "description": p.description,
                 "organism": p.organism, "created_at": p.created_at.isoformat() if p.created_at else "",
                 "n_datasets": db.query(Dataset).filter(Dataset.project_id == p.id).count(),
                 "n_tasks": db.query(ResearchTask).filter(ResearchTask.project_id == p.id).count()}
                for p in db.query(Project).order_by(Project.created_at.desc()).all()]


@app.get("/api/projects/{project_id}")
def get_project(project_id: str) -> dict[str, Any]:
    with SessionLocal() as db:
        p = db.get(Project, project_id)
        if p is None:
            raise HTTPException(404, "Project not found")
        datasets = db.query(Dataset).filter(Dataset.project_id == project_id).all()
        tasks = db.query(ResearchTask).filter(ResearchTask.project_id == project_id).all()
        return {"id": p.id, "name": p.name, "description": p.description,
                "organism": p.organism, "created_at": p.created_at.isoformat(),
                "datasets": [{"id": d.id, "file_name": d.file_name, "file_type": d.file_type,
                              "file_size": d.file_size, "sha256": d.sha256,
                              "kind": (d.metadata_json or {}).get("kind", ""),
                              "created_at": d.created_at.isoformat()} for d in datasets],
                "tasks": [{"id": t.id, "task_name": t.task_name, "task_status": t.task_status,
                           "current_stage": t.current_stage} for t in tasks]}


@app.delete("/api/projects/{project_id}")
def delete_project(project_id: str) -> dict[str, Any]:
    with SessionLocal() as db:
        p = db.get(Project, project_id)
        if p is None:
            raise HTTPException(404, "Project not found")
        db.delete(p)
        db.commit()
    target = storage.project_dir(project_id)
    if target.is_dir():
        shutil.rmtree(target, ignore_errors=True)
    return {"id": project_id, "deleted": True}


@app.post("/api/projects/{project_id}/datasets")
def upload_dataset(project_id: str, file: UploadFile = File(...),
                   kind: str = Form("OTHER")) -> dict[str, Any]:
    with SessionLocal() as db:
        if db.get(Project, project_id) is None:
            raise HTTPException(404, "Project not found")
    kind = kind.upper()
    if kind not in ALLOWED_KINDS:
        raise HTTPException(400, f"Invalid kind; allowed: {sorted(ALLOWED_KINDS)}")
    name = safe_component(file.filename or "upload")
    suffix = Path(name).suffix.lower()
    if suffix not in ALLOWED_UPLOAD_EXT:
        raise HTTPException(400, f"File type not allowed: {suffix}")
    try:
        saved = storage.save_upload(project_id, name, file.file)
    except ValueError as exc:
        raise HTTPException(413, str(exc)) from exc
    with SessionLocal() as db:
        ds = Dataset(project_id=project_id, file_name=saved["file_name"],
                     file_type=suffix, file_size=saved["file_size"], sha256=saved["sha256"],
                     storage_path=saved["storage_path"],
                     metadata_json={"kind": kind, "original_name": file.filename})
        db.add(ds)
        db.commit()
        return {"id": ds.id, **saved, "kind": kind, "project_id": project_id}


@app.get("/api/datasets/{dataset_id}")
def get_dataset(dataset_id: str) -> dict[str, Any]:
    with SessionLocal() as db:
        d = db.get(Dataset, dataset_id)
        if d is None:
            raise HTTPException(404, "Dataset not found")
        return {"id": d.id, "project_id": d.project_id, "file_name": d.file_name,
                "file_type": d.file_type, "file_size": d.file_size, "sha256": d.sha256,
                "storage_path": d.storage_path, "metadata": d.metadata_json,
                "created_at": d.created_at.isoformat()}


# ---------------------------------------------------------------------------
# Tasks
# ---------------------------------------------------------------------------
@app.post("/api/tasks")
def create_task(body: TaskCreate) -> dict[str, Any]:
    with SessionLocal() as db:
        if db.get(Project, body.project_id) is None:
            raise HTTPException(404, "Project not found")
        t = ResearchTask(project_id=body.project_id,
                         task_name=body.task_name or "RNA-seq research task",
                         research_question=body.research_question,
                         analysis_config=body.analysis_config, task_status="queued",
                         current_stage="queued")
        db.add(t)
        db.commit()
        task_id = t.id
    storage.ensure_task_tree(body.project_id, task_id)
    enqueue(task_id, mode="start", idempotency_key=f"start:{task_id}")
    return {"id": task_id, "task_status": "queued", "current_stage": "queued",
            "project_id": body.project_id}


@app.get("/api/tasks")
def list_tasks(project_id: str | None = None) -> list[dict[str, Any]]:
    with SessionLocal() as db:
        q = db.query(ResearchTask)
        if project_id:
            q = q.filter(ResearchTask.project_id == project_id)
        return [{"id": t.id, "project_id": t.project_id, "task_name": t.task_name,
                 "research_question": t.research_question, "task_status": t.task_status,
                 "current_stage": t.current_stage, "research_plan": t.research_plan,
                 "analysis_config": t.analysis_config, "error_message": t.error_message,
                 "created_at": t.created_at.isoformat(), "updated_at": t.updated_at.isoformat()}
                for t in q.order_by(ResearchTask.created_at.desc()).all()]


@app.get("/api/tasks/{task_id}")
def get_task(task_id: str) -> dict[str, Any]:
    with SessionLocal() as db:
        t = _get_task(db, task_id)
        approvals = db.query(Approval).filter(Approval.task_id == task_id).all()
        runs = db.query(PipelineRun).filter(PipelineRun.task_id == task_id).all()
        return {
            "id": t.id, "project_id": t.project_id, "task_name": t.task_name,
            "research_question": t.research_question, "task_status": t.task_status,
            "current_stage": t.current_stage, "research_plan": t.research_plan,
            "analysis_config": t.analysis_config, "error_message": t.error_message,
            "created_at": t.created_at.isoformat(), "updated_at": t.updated_at.isoformat(),
            "approvals": [{"id": a.id, "type": a.approval_type, "status": a.status,
                           "decided_at": a.decided_at.isoformat() if a.decided_at else ""}
                          for a in approvals],
            "pipeline_runs": [{"id": r.id, "pipeline_type": r.pipeline_type,
                               "remote_provider": r.remote_provider, "status": r.status,
                               "workflow_id": r.workflow_id, "invocation_id": r.invocation_id,
                               "remote_history_id": r.remote_history_id,
                               "output_manifest": r.output_manifest} for r in runs],
            "checkpoint": _checkpoint_summary(task_id),
        }


@app.post("/api/tasks/{task_id}/approve")
def approve(task_id: str, body: DecisionRequest) -> dict[str, Any]:
    with SessionLocal() as db:
        _get_task(db, task_id)
    return decide_approval(task_id, "approve", body.note, body.overrides)


@app.post("/api/tasks/{task_id}/reject")
def reject(task_id: str, body: DecisionRequest) -> dict[str, Any]:
    with SessionLocal() as db:
        _get_task(db, task_id)
    return decide_approval(task_id, "reject", body.note)


@app.post("/api/tasks/{task_id}/cancel")
def cancel(task_id: str) -> dict[str, Any]:
    with SessionLocal() as db:
        _get_task(db, task_id)
    return cancel_task(task_id)


@app.post("/api/tasks/{task_id}/provide-input")
def provide(task_id: str, body: InputRequest) -> dict[str, Any]:
    with SessionLocal() as db:
        _get_task(db, task_id)
    try:
        return provide_input(task_id, body.answers)
    except InvalidTaskInterruptState as exc:
        raise HTTPException(409, str(exc)) from exc


@app.post("/api/tasks/{task_id}/authorize-upload")
def authorize(task_id: str, body: UploadAuthRequest) -> dict[str, Any]:
    with SessionLocal() as db:
        _get_task(db, task_id)
    result = authorize_upload(task_id, body.confirm, body.note)
    result["warning"] = ("Raw FASTQ will be sent to an external server only after this recorded consent. "
                         "For sensitive data use your own Galaxy instance.")
    return result


@app.get("/api/tasks/{task_id}/agents")
def agents(task_id: str) -> dict[str, Any]:
    with SessionLocal() as db:
        _get_task(db, task_id)
        recent = (db.query(AgentEvent).filter(AgentEvent.task_id == task_id)
                  .order_by(AgentEvent.id.desc()).limit(20).all())
    cp = _checkpoint_summary(task_id)
    return {"current_agent": cp.get("current_agent"), "current_stage": cp.get("current_stage"),
            "agents": [{"name": a, "tools": registry.names_for(a),
                        "max_tool_rounds": 5, "recent_events": sum(1 for e in recent if e.agent_name == a)}
                       for a in AGENTS],
            "recent_events": [_event_dict(e) for e in reversed(recent)]}


@app.get("/api/tasks/{task_id}/events")
def events(task_id: str, after_id: int = 0, limit: int = Query(500, le=2000)) -> list[dict[str, Any]]:
    with SessionLocal() as db:
        _get_task(db, task_id)
        rows = (db.query(AgentEvent).filter(AgentEvent.task_id == task_id, AgentEvent.id > after_id)
                .order_by(AgentEvent.id).limit(limit).all())
        return [_event_dict(e) for e in rows]


@app.get("/api/tasks/{task_id}/events/stream")
def event_stream(task_id: str, after_id: int = 0, timeout_seconds: int = Query(60, le=300)):
    def generate():
        last = after_id
        deadline = time.monotonic() + timeout_seconds
        while time.monotonic() < deadline:
            with SessionLocal() as db:
                rows = (db.query(AgentEvent)
                        .filter(AgentEvent.task_id == task_id, AgentEvent.id > last)
                        .order_by(AgentEvent.id).limit(100).all())
                task = db.get(ResearchTask, task_id)
                status = task.task_status if task else "unknown"
                for r in rows:
                    last = r.id
                    yield f"data: {json.dumps(_event_dict(r), ensure_ascii=False)}\n\n"
                done = status in {"completed", "failed", "cancelled", "rejected", "needs_attention"}
            yield f"event: status\ndata: {json.dumps({'task_status': status})}\n\n"
            if done:
                break
            time.sleep(1.0)
    return StreamingResponse(generate(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.get("/api/tasks/{task_id}/logs")
def logs(task_id: str) -> dict[str, Any]:
    with SessionLocal() as db:
        t = _get_task(db, task_id)
        log_path = _task_dir(t) / "logs" / "agent_events.jsonl"
    lines = log_path.read_text(encoding="utf-8", errors="replace").splitlines()[-500:] \
        if log_path.is_file() else []
    return {"task_id": task_id, "n_lines": len(lines), "lines": lines}


# ---------------------------------------------------------------------------
# Results / evidence / reports / files
# ---------------------------------------------------------------------------
@app.get("/api/tasks/{task_id}/results")
def results(task_id: str) -> dict[str, Any]:
    with SessionLocal() as db:
        t = _get_task(db, task_id)
        rows = db.query(AnalysisResult).filter(AnalysisResult.task_id == task_id).all()
        artifacts = [{"id": r.id, "result_type": r.result_type, "file_path": r.file_path,
                      "metadata": r.metadata_json, "created_at": r.created_at.isoformat()}
                     for r in rows]
    def load(rel: str, default: Any = None) -> Any:
        try:
            return storage.read_json(storage.absolute(rel), default)
        except Exception:  # noqa: BLE001
            return default
    by_type: dict[str, list[dict[str, Any]]] = {}
    for a in artifacts:
        by_type.setdefault(a["result_type"], []).append(a)
    def first(rtype: str) -> str:
        return by_type.get(rtype, [{}])[0].get("file_path", "")
    return {
        "task_id": task_id, "artifacts": artifacts, "by_type": by_type,
        "analysis_metadata": load(first("analysis_metadata"), {}),
        "qc_report": load(first("qc_report"), {}),
        "enrichment_summary": load(first("enrichment_summary"), {}),
        "plots": load(first("plots_manifest"), {}),
        "review": load(first("review_result"), {}),
        "tables": {
            "deseq2_results": first("deseq2_results"),
            "significant_genes": first("significant_genes"),
            "go_enrichment": first("go_enrichment"),
            "reactome_enrichment": first("reactome_enrichment"),
        },
    }


@app.get("/api/tasks/{task_id}/evidence")
def evidence(task_id: str) -> dict[str, Any]:
    with SessionLocal() as db:
        _get_task(db, task_id)
        rows = db.query(EvidenceRecord).filter(EvidenceRecord.task_id == task_id).all()
        records = [{"id": r.id, "evidence_type": r.evidence_type, "source_id": r.source_id,
                    "source_url": r.source_url, "title": r.title, "summary": r.summary,
                    "metadata": r.evidence_metadata, "created_at": r.created_at.isoformat()}
                   for r in rows]
        lit_row = (db.query(AnalysisResult)
                   .filter(AnalysisResult.task_id == task_id,
                           AnalysisResult.result_type == "literature_evidence")
                   .order_by(AnalysisResult.created_at.desc()).first())
        lit = storage.read_json(storage.absolute(lit_row.file_path), {}) if lit_row else {}
    cp = _checkpoint_summary(task_id)
    return {"task_id": task_id, "records": records, "n_records": len(records),
            "literature_evidence": lit,
            "candidate_genes": cp.get("candidate_genes", []),
            "pathways": cp.get("pathways", [])}


@app.get("/api/tasks/{task_id}/report")
def report(task_id: str) -> dict[str, Any]:
    with SessionLocal() as db:
        t = _get_task(db, task_id)
        rows = db.query(Report).filter(Report.task_id == task_id).all()
        files = [{"id": r.id, "report_type": r.report_type, "report_path": r.report_path,
                  "created_at": r.created_at.isoformat()} for r in rows]
    md = next((f for f in files if f["report_type"] == "markdown"), None)
    content = ""
    if md:
        p = storage.absolute(md["report_path"])
        if p.is_file():
            content = p.read_text(encoding="utf-8", errors="replace")
    return {"task_id": task_id, "files": files, "markdown": content}


@app.get("/api/tasks/{task_id}/files/{file_path:path}")
def task_file(task_id: str, file_path: str):
    """Download a task artifact. Path traversal and project ownership are checked."""
    with SessionLocal() as db:
        t = _get_task(db, task_id)
        owned = {r.file_path for r in db.query(AnalysisResult)
                 .filter(AnalysisResult.task_id == task_id).all()}
        owned |= {r.report_path for r in db.query(Report).filter(Report.task_id == task_id).all()}
        owned |= {r.storage_path for r in db.query(Dataset)
                  .filter(Dataset.project_id == t.project_id).all()}
    if file_path not in owned:
        raise HTTPException(403, "File is not registered for this task/project")
    try:
        path = storage.absolute(file_path)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    if not path.is_file():
        raise HTTPException(404, "File not found")
    return FileResponse(path, filename=path.name)


@app.get("/api/tasks/{task_id}/table")
def task_table(task_id: str, result_type: str = Query(...), limit: int = Query(100, le=1000),
               offset: int = 0, search: str = ""):
    import pandas as pd
    with SessionLocal() as db:
        _get_task(db, task_id)
        row = (db.query(AnalysisResult)
               .filter(AnalysisResult.task_id == task_id, AnalysisResult.result_type == result_type)
               .order_by(AnalysisResult.created_at.desc()).first())
        if row is None:
            raise HTTPException(404, "Result table not found")
        rel = row.file_path
    df = pd.read_csv(storage.absolute(rel))
    if search:
        mask = df.astype(str).apply(lambda c: c.str.contains(search, case=False, na=False)).any(axis=1)
        df = df[mask]
    total = len(df)
    page = df.iloc[offset: offset + limit]
    return {"columns": list(df.columns),
            "rows": json.loads(page.to_json(orient="records", date_format="iso")),
            "total": int(total), "limit": limit, "offset": offset}


# Mount built frontend if present (production mode).
_dist = PROJECT_ROOT / "frontend" / "dist"
if _dist.is_dir():
    from fastapi.staticfiles import StaticFiles
    app.mount("/", StaticFiles(directory=str(_dist), html=True), name="frontend")
