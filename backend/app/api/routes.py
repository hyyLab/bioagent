"""All REST API routes."""
from __future__ import annotations

import asyncio
import json
import queue
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse, StreamingResponse
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database import db_session, get_session_local
from app.events import event_bus, iter_events, record_event, sse_format
from app.graph import runner
from app.models import AnalysisResult, Dataset, EvidenceRecord, Project, Report, ResearchTask
from app.schemas import (ProjectCreate, ProjectUpdate, TaskCreate, TaskInputAnswer,
                         UploadAuthorization)
from app.storage import (dataset_dir, project_dir, rel_path, remove_task_tree,
                         safe_join, save_upload, sha256_of, task_dir, write_manifest)

router = APIRouter(prefix="/api")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _uid(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


def _task_out(t: ResearchTask) -> dict:
    return {
        "id": t.id, "project_id": t.project_id, "task_name": t.task_name,
        "research_question": t.research_question, "task_status": t.task_status,
        "current_stage": t.current_stage, "research_plan": t.research_plan or {},
        "analysis_config": t.analysis_config or {}, "needs_user_input": t.needs_user_input or {},
        "approval": t.approval or {}, "upload_authorization": t.upload_authorization or {},
        "error_message": t.error_message or "",
        "created_at": t.created_at.isoformat() if t.created_at else "",
        "updated_at": t.updated_at.isoformat() if t.updated_at else "",
    }


# ---------------------------------------------------------------------------
# Health / dashboard
# ---------------------------------------------------------------------------

@router.get("/health")
def health():
    from app.llm.provider import llm_mode_label
    from app.services import galaxy_service

    s = get_settings()
    return {
        "status": "ok",
        "time": _now().isoformat(),
        "llm_mode": llm_mode_label(),
        "galaxy_configured": galaxy_service.is_configured(),
        "galaxy_url": s.galaxy_url,
        "storage_root": str(s.storage_path),
        "database": str(s.database_path),
        "app_env": s.app_env,
    }


@router.get("/dashboard")
def dashboard(db: Session = Depends(db_session)):
    projects = db.query(Project).order_by(Project.created_at.desc()).all()
    tasks = db.query(ResearchTask).order_by(ResearchTask.created_at.desc()).all()
    status_counts: dict[str, int] = {}
    for t in tasks:
        status_counts[t.task_status] = status_counts.get(t.task_status, 0) + 1
    return {
        "n_projects": len(projects),
        "n_tasks": len(tasks),
        "tasks_by_status": status_counts,
        "recent_projects": [
            {"id": p.id, "name": p.name, "organism": p.organism,
             "created_at": p.created_at.isoformat() if p.created_at else ""}
            for p in projects[:5]
        ],
        "recent_tasks": [_task_out(t) for t in tasks[:8]],
    }


# ---------------------------------------------------------------------------
# Projects
# ---------------------------------------------------------------------------

@router.post("/projects")
def create_project(payload: ProjectCreate, db: Session = Depends(db_session)):
    p = Project(id=_uid("proj"), name=payload.name, description=payload.description,
                organism=payload.organism)
    db.add(p)
    db.commit()
    project_dir(p.id)
    return {"id": p.id, "name": p.name}


@router.get("/projects")
def list_projects(db: Session = Depends(db_session)):
    rows = db.query(Project).order_by(Project.created_at.desc()).all()
    out = []
    for p in rows:
        n_tasks = db.query(ResearchTask).filter(ResearchTask.project_id == p.id).count()
        n_datasets = db.query(Dataset).filter(Dataset.project_id == p.id).count()
        out.append({"id": p.id, "name": p.name, "description": p.description, "organism": p.organism,
                    "n_tasks": n_tasks, "n_datasets": n_datasets,
                    "created_at": p.created_at.isoformat() if p.created_at else ""})
    return out


@router.get("/projects/{project_id}")
def get_project(project_id: str, db: Session = Depends(db_session)):
    p = db.get(Project, project_id)
    if not p:
        raise HTTPException(404, "project not found")
    datasets = db.query(Dataset).filter(Dataset.project_id == project_id).all()
    tasks = (db.query(ResearchTask).filter(ResearchTask.project_id == project_id)
             .order_by(ResearchTask.created_at.desc()).all())
    return {
        "id": p.id, "name": p.name, "description": p.description, "organism": p.organism,
        "created_at": p.created_at.isoformat() if p.created_at else "",
        "datasets": [{"id": d.id, "file_name": d.file_name, "file_type": d.file_type,
                      "file_size": d.file_size, "sha256": d.sha256, "organism": d.organism,
                      "created_at": d.created_at.isoformat() if d.created_at else ""} for d in datasets],
        "tasks": [_task_out(t) for t in tasks],
    }


@router.patch("/projects/{project_id}")
def update_project(project_id: str, payload: ProjectUpdate, db: Session = Depends(db_session)):
    p = db.get(Project, project_id)
    if not p:
        raise HTTPException(404, "project not found")
    if payload.name is not None:
        p.name = payload.name
    if payload.description is not None:
        p.description = payload.description
    if payload.organism is not None:
        p.organism = payload.organism
    p.updated_at = _now()
    db.commit()
    return {"id": p.id, "name": p.name, "organism": p.organism}


@router.delete("/projects/{project_id}")
def delete_project(project_id: str, db: Session = Depends(db_session)):
    p = db.get(Project, project_id)
    if not p:
        raise HTTPException(404, "project not found")
    import shutil

    pd_ = project_dir(project_id)
    db.delete(p)
    db.commit()
    if pd_.exists():
        shutil.rmtree(pd_, ignore_errors=True)
    return {"deleted": project_id}


# ---------------------------------------------------------------------------
# Datasets
# ---------------------------------------------------------------------------

ALLOWED_TYPES = {"fastq", "fastq_r2", "count_matrix", "metadata"}


def _guess_file_type(file_name: str, declared: str | None) -> str:
    if declared in ALLOWED_TYPES:
        return declared
    low = file_name.lower()
    if low.endswith((".fastq.gz", ".fq.gz", ".fastq", ".fq")):
        if "r2" in low or "_2." in low:
            return "fastq_r2"
        return "fastq"
    if "metadata" in low or "sample" in low or "design" in low:
        return "metadata"
    return "count_matrix"


@router.post("/projects/{project_id}/datasets")
async def upload_dataset(project_id: str, files: list[UploadFile] = File(...),
                         file_type: str | None = Query(default=None),
                         db: Session = Depends(db_session)):
    p = db.get(Project, project_id)
    if not p:
        raise HTTPException(404, "project not found")
    dest = dataset_dir(project_id)
    saved = []
    for f in files:
        ftype = _guess_file_type(f.filename or "", file_type)
        try:
            path, size, sha = save_upload(dest, f.filename or "upload.bin", f.file)
        except Exception as e:
            raise HTTPException(400, str(e)) from e
        ds = Dataset(id=_uid("ds"), project_id=project_id, file_name=path.name,
                     file_type=ftype, file_size=size, sha256=sha,
                     storage_path=rel_path(path), organism=p.organism or "")
        db.add(ds)
        db.commit()
        saved.append({"id": ds.id, "file_name": ds.file_name, "file_type": ds.file_type,
                      "file_size": ds.file_size, "sha256": ds.sha256})
    return saved


@router.get("/datasets/{dataset_id}")
def get_dataset(dataset_id: str, db: Session = Depends(db_session)):
    d = db.get(Dataset, dataset_id)
    if not d:
        raise HTTPException(404, "dataset not found")
    return {"id": d.id, "project_id": d.project_id, "file_name": d.file_name,
            "file_type": d.file_type, "file_size": d.file_size, "sha256": d.sha256,
            "organism": d.organism, "created_at": d.created_at.isoformat() if d.created_at else ""}


@router.get("/datasets/{dataset_id}/preview")
def preview_dataset(dataset_id: str, rows: int = 8, db: Session = Depends(db_session)):
    d = db.get(Dataset, dataset_id)
    if not d:
        raise HTTPException(404, "dataset not found")
    if d.file_type in ("fastq", "fastq_r2"):
        from app.storage import abs_path

        path = abs_path(d.storage_path)
        import gzip

        opener = gzip.open if path.name.endswith(".gz") else open
        lines = []
        with opener(path, "rt", encoding="utf-8", errors="replace") as f:
            for i, line in enumerate(f):
                if i >= rows * 4:
                    break
                lines.append(line.rstrip("\n"))
        return {"kind": "fastq", "lines": lines}
    from app.services.qc_matrix import read_table
    from app.storage import abs_path

    try:
        df = read_table(abs_path(d.storage_path))
    except Exception as e:
        return {"kind": "table", "error": str(e)}
    return {"kind": "table", "columns": [str(c) for c in df.columns[:12]],
            "n_rows": int(df.shape[0]), "n_cols": int(df.shape[1]),
            "rows": df.iloc[:rows, :12].reset_index().astype(str).values.tolist()}


# ---------------------------------------------------------------------------
# Tasks
# ---------------------------------------------------------------------------

@router.post("/tasks")
def create_task(payload: TaskCreate, db: Session = Depends(db_session)):
    p = db.get(Project, payload.project_id)
    if not p:
        raise HTTPException(404, "project not found")
    if not db.query(Dataset).filter(Dataset.project_id == payload.project_id).count():
        raise HTTPException(400, "project has no datasets; upload data first")
    t = ResearchTask(
        id=_uid("task"), project_id=payload.project_id,
        task_name=payload.task_name or payload.research_question[:80],
        research_question=payload.research_question,
        task_status="queued", current_stage="queued",
        analysis_config={
            "dataset_ids": payload.dataset_ids,
            "group_column": payload.group_column,
            "control_label": payload.control_label,
            "treatment_label": payload.treatment_label,
            "batch_column": payload.batch_column,
            "padj_threshold": payload.padj_threshold,
            "lfc_threshold": payload.lfc_threshold,
            "organism": p.organism,
        },
    )
    db.add(t)
    db.commit()
    task_dir(payload.project_id, t.id)
    record_event(t.id, "SupervisorAgent", "agent_start",
                 input_summary={"created": True, "research_question": payload.research_question[:200]})
    return _task_out(t)


@router.get("/tasks")
def list_tasks(project_id: str | None = None, db: Session = Depends(db_session)):
    q = db.query(ResearchTask).order_by(ResearchTask.created_at.desc())
    if project_id:
        q = q.filter(ResearchTask.project_id == project_id)
    return [_task_out(t) for t in q.limit(100).all()]


@router.get("/tasks/{task_id}")
def get_task(task_id: str, db: Session = Depends(db_session)):
    t = db.get(ResearchTask, task_id)
    if not t:
        raise HTTPException(404, "task not found")
    return _task_out(t)


@router.post("/tasks/{task_id}/approve")
def approve_task(task_id: str, comment: str = "", edited_plan: dict | None = None,
                 db: Session = Depends(db_session)):
    t = db.get(ResearchTask, task_id)
    if not t:
        raise HTTPException(404, "task not found")
    if t.task_status not in ("waiting_approval", "running"):
        raise HTTPException(409, f"task is not waiting for approval (status={t.task_status})")
    t.approval = {"decision": "approved", "comment": comment, "approved_by": "user",
                  "at": _now().isoformat(), "edited_plan": edited_plan}
    t.task_status = "running"
    t.updated_at = _now()
    db.commit()
    runner.update_state(task_id, {"approval_status": "approved", "approval": t.approval})
    record_event(task_id, "SupervisorAgent", "human_approval",
                 input_summary={"gate": "research_plan", "decision": "approved", "comment": comment[:200]})
    threading.Thread(target=_resume_task, args=(task_id,), daemon=True).start()
    return {"status": "approved"}


@router.post("/tasks/{task_id}/reject")
def reject_task(task_id: str, comment: str = "", db: Session = Depends(db_session)):
    t = db.get(ResearchTask, task_id)
    if not t:
        raise HTTPException(404, "task not found")
    t.approval = {"decision": "rejected", "comment": comment, "at": _now().isoformat()}
    t.task_status = "running"  # graph will move it to failed via finish_rejected
    db.commit()
    runner.update_state(task_id, {"approval_status": "rejected", "approval": t.approval})
    threading.Thread(target=_resume_task, args=(task_id,), daemon=True).start()
    return {"status": "rejected"}


@router.post("/tasks/{task_id}/authorize-upload")
def authorize_upload(task_id: str, payload: UploadAuthorization, db: Session = Depends(db_session)):
    t = db.get(ResearchTask, task_id)
    if not t:
        raise HTTPException(404, "task not found")
    if payload.decision not in ("authorized", "denied"):
        raise HTTPException(400, "decision must be authorized|denied")
    record = {
        "decision": payload.decision, "target_url": payload.target_url,
        "file_names": payload.file_names, "authorized_by": payload.authorized_by,
        "note": payload.note, "at": _now().isoformat(),
    }
    t.upload_authorization = record
    t.task_status = "running"
    t.updated_at = _now()
    db.commit()
    runner.update_state(task_id, {"upload_authorization": record})
    threading.Thread(target=_resume_task, args=(task_id,), daemon=True).start()
    return record


@router.post("/tasks/{task_id}/input")
def provide_input(task_id: str, payload: TaskInputAnswer, db: Session = Depends(db_session)):
    t = db.get(ResearchTask, task_id)
    if not t:
        raise HTTPException(404, "task not found")
    if t.task_status != "waiting_user":
        raise HTTPException(409, f"task is not waiting for user input (status={t.task_status})")
    answer = payload.answer.strip()
    plan = dict(t.research_plan or {})
    cfg = dict(t.analysis_config or {})
    low = answer.lower()

    # Human gate for normalized-data blocks (spec 4.3B / 7.x):
    # - an explicit TPM/FPKM admission terminates the task honestly (checked first)
    # - explicit raw-count confirmation unblocks the QC block (recorded in state)
    if any(k in low for k in ("tpm", "fpkm", "归一化")):
        msg = ("用户确认上传的是归一化表达量（TPM/FPKM），不满足差异表达分析对原始计数的要求；"
               "任务已按规格终止，未执行任何统计。请上传 gene-level raw count matrix 后重新发起任务。")
        t.needs_user_input = {}
        t.task_status = "failed"
        t.error_message = msg
        t.updated_at = _now()
        db.commit()
        runner.update_state(task_id, {"needs_user_input": {}, "unit_override": None,
                                      "execution_errors": [msg], "approval_status": "rejected"})
        record_event(task_id, "SupervisorAgent", "human_approval",
                     input_summary={"gate": "unit_type", "answer": answer[:200], "result": "task_terminated"})
        return {"status": "terminated", "message": msg}

    unit_override = None
    confirmed_raw = "确认为原始counts" in low.replace(" ", "") or (
        any(k in low for k in ("原始", "raw count", "raw_count", "counts")) and
        any(k in low for k in ("确认", "是", "对", "没错", "yes", "confirm")))
    if confirmed_raw:
        unit_override = {"confirmed": "raw_counts", "by": "user", "answer": answer[:300],
                         "at": _now().isoformat()}

    # apply obvious structured answers
    if not plan.get("organism"):
        if "homo sapiens" in low or "人类" in answer or "人源" in answer:
            plan["organism"] = "Homo sapiens"
        elif "mus musculus" in low or "小鼠" in answer:
            plan["organism"] = "Mus musculus"
        elif "rat" in low or "大鼠" in answer:
            plan["organism"] = "Rattus norvegicus"
        elif "zebrafish" in low or "斑马鱼" in answer:
            plan["organism"] = "Danio rerio"
    if not plan.get("data_input_type") or plan.get("data_input_type") == "unknown":
        if "count" in low or "计数" in answer or "矩阵" in answer:
            plan["data_input_type"] = "count_matrix"
        elif "fastq" in low:
            plan["data_input_type"] = "FASTQ"
    t.research_question = (t.research_question or "") + f"\n[用户补充] {answer}"
    t.research_plan = plan
    t.analysis_config = cfg
    t.needs_user_input = {}
    t.task_status = "running"
    t.updated_at = _now()
    db.commit()
    state_values = {"user_request": t.research_question, "research_plan": plan, "needs_user_input": {}}
    if unit_override:
        state_values["unit_override"] = unit_override
        record_event(task_id, "SupervisorAgent", "human_approval",
                     input_summary={"gate": "unit_type", "confirmed": "raw_counts"})
    runner.update_state(task_id, state_values)
    record_event(task_id, "SupervisorAgent", "human_approval",
                 input_summary={"gate": "user_input", "answer": answer[:200]})
    threading.Thread(target=_resume_task, args=(task_id,), daemon=True).start()
    return {"status": "resumed", "research_plan": plan}


@router.post("/tasks/{task_id}/cancel")
def cancel_task(task_id: str, db: Session = Depends(db_session)):
    t = db.get(ResearchTask, task_id)
    if not t:
        raise HTTPException(404, "task not found")
    if t.task_status in ("completed", "failed", "cancelled"):
        return {"status": t.task_status, "note": "task already finished"}
    runner.cancel_task(task_id)
    return {"status": "cancelled"}


def _resume_task(task_id: str) -> None:
    """API-triggered resume. Mirrors the worker's failure handling so a
    crashed node always ends in an honest terminal status."""
    from datetime import datetime, timezone as _tz

    try:
        runner.execute(task_id)
    except Exception as e:
        import traceback

        traceback.print_exc()
        from app.models import ResearchTask

        with get_session_local()() as s:
            row = s.get(ResearchTask, task_id)
            if row and row.task_status not in ("completed", "failed", "cancelled"):
                row.task_status = "failed"
                row.error_message = f"{type(e).__name__}: {e}"[:1000]
                row.updated_at = datetime.now(_tz.utc)
                s.commit()


# ---------------------------------------------------------------------------
# Agent trace endpoints
# ---------------------------------------------------------------------------

@router.get("/tasks/{task_id}/agents")
def task_agents(task_id: str, db: Session = Depends(db_session)):
    from app.models import AgentEvent

    rows = (db.query(AgentEvent).filter(AgentEvent.task_id == task_id)
            .order_by(AgentEvent.id.asc()).all())
    agents: dict[str, dict] = {}
    order: list[str] = []
    for r in rows:
        a = agents.setdefault(r.agent_name, {
            "agent_name": r.agent_name, "n_events": 0, "n_tool_calls": 0,
            "tool_names": [], "status": "running", "first_seen": r.created_at.isoformat(),
            "last_seen": r.created_at.isoformat(),
        })
        if r.agent_name not in order:
            order.append(r.agent_name)
        a["n_events"] += 1
        if r.event_type == "tool_result":
            a["n_tool_calls"] += 1
            if r.tool_name and r.tool_name not in a["tool_names"]:
                a["tool_names"].append(r.tool_name)
        if r.event_type == "agent_failed":
            a["status"] = r.status or "error"
        elif r.event_type == "agent_completed" and a["status"] == "running":
            a["status"] = "completed"
        a["last_seen"] = r.created_at.isoformat()
    return {"agents": [agents[o] for o in order if o in agents]}


@router.get("/tasks/{task_id}/events")
def task_events(task_id: str, after_id: int = 0, limit: int = 500):
    events = list(iter_events(task_id, after_id))
    return events[:limit]


@router.get("/tasks/{task_id}/logs")
def task_logs(task_id: str):
    lines = []
    for e in iter_events(task_id):
        ts = e.get("created_at", "")[11:19]
        tool = f" tool={e['tool_name']}" if e.get("tool_name") else ""
        lines.append(f"{ts} [{e['agent_name']}] {e['event_type']}{tool} status={e['status']}")
    return "\n".join(lines)


@router.get("/tasks/{task_id}/events/stream")
async def stream_events(task_id: str, after_id: int = 0):
    sub = event_bus.subscribe(task_id)

    async def gen():
        try:
            for ev in iter_events(task_id, after_id):
                yield sse_format(ev)
            while True:
                try:
                    ev = await asyncio.to_thread(sub.q.get, True, 15)
                    yield sse_format(ev)
                except queue.Empty:
                    yield ": keepalive\n\n"
        finally:
            event_bus.unsubscribe(sub)

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


# ---------------------------------------------------------------------------
# Results / evidence / report / files
# ---------------------------------------------------------------------------

@router.get("/tasks/{task_id}/results")
def task_results(task_id: str, db: Session = Depends(db_session)):
    rows = db.query(AnalysisResult).filter(AnalysisResult.task_id == task_id).all()
    grouped: dict[str, list] = {}
    for r in rows:
        grouped.setdefault(r.result_type.split(":")[0], []).append({
            "id": r.id, "result_type": r.result_type, "file_path": r.file_path,
            "file_name": Path(r.file_path).name, "metadata": r.result_metadata or {},
            "url": f"/api/files/{r.file_path}",
            "created_at": r.created_at.isoformat() if r.created_at else "",
        })
    return grouped


@router.get("/tasks/{task_id}/evidence")
def task_evidence(task_id: str, db: Session = Depends(db_session)):
    rows = (db.query(EvidenceRecord).filter(EvidenceRecord.task_id == task_id)
            .order_by(EvidenceRecord.created_at.desc()).all())
    return [{
        "id": r.id, "evidence_type": r.evidence_type, "source_id": r.source_id,
        "source_url": r.source_url, "title": r.title, "summary": r.summary,
        "evidence_metadata": r.evidence_metadata or {},
        "created_at": r.created_at.isoformat() if r.created_at else "",
    } for r in rows]


@router.get("/tasks/{task_id}/report")
def task_report(task_id: str, db: Session = Depends(db_session)):
    rows = db.query(Report).filter(Report.task_id == task_id).all()
    if not rows:
        raise HTTPException(404, "report not generated yet")
    from app.storage import abs_path

    return [{
        "report_type": r.report_type, "path": r.report_path,
        "url": f"/api/files/{r.report_path}",
        "created_at": r.created_at.isoformat() if r.created_at else "",
    } for r in rows]


@router.get("/tasks/{task_id}/report/download")
def download_report(task_id: str, format: str = "markdown", db: Session = Depends(db_session)):
    from app.storage import abs_path

    fmt_map = {"markdown": "markdown", "md": "markdown", "html": "html", "pdf": "pdf"}
    want = fmt_map.get(format.lower())
    if not want:
        raise HTTPException(400, "format must be markdown|html|pdf")
    row = (db.query(Report).filter(Report.task_id == task_id, Report.report_type == want)
           .order_by(Report.created_at.desc()).first())
    if not row:
        raise HTTPException(404, f"no {want} report for this task")
    p = abs_path(row.report_path)
    if not p.exists():
        raise HTTPException(404, "report file missing on disk")
    media = {"markdown": "text/markdown", "html": "text/html", "pdf": "application/pdf"}[want]
    return FileResponse(p, media_type=media, filename=p.name)


@router.get("/files/{rel_path:path}")
def get_file(rel_path: str, as_attachment: bool = False):
    try:
        p = safe_join(rel_path)
    except Exception:
        raise HTTPException(403, "forbidden path")
    if not p.exists() or not p.is_file():
        raise HTTPException(404, "file not found")
    if as_attachment or p.suffix.lower() in (".csv", ".png", ".pdf"):
        return FileResponse(p, filename=p.name)
    return FileResponse(p)
