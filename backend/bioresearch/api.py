from __future__ import annotations

import asyncio
import json
import platform
import sys
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncIterator

from fastapi import APIRouter, Depends, FastAPI, File, Form, HTTPException, Query, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, StreamingResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from bioresearch.config import get_settings
from bioresearch.db import SessionLocal, get_db, init_db
from bioresearch.models import (
    AgentEvent,
    AnalysisResult,
    Dataset,
    EvidenceRecord,
    Project,
    ResearchTask,
)
from bioresearch.schemas import (
    ApprovalRequest,
    DatasetOut,
    EventOut,
    ProjectCreate,
    ProjectOut,
    TaskCreate,
    TaskOut,
)
from bioresearch.services.galaxy import (
    GalaxyConfigurationError,
    check_galaxy_connection,
    get_galaxy_workflows,
    validate_galaxy_workflow,
)
from bioresearch.services.storage import (
    StorageError,
    resolve_storage_path,
    safe_child,
    save_upload,
)
from bioresearch.worker import worker


@asynccontextmanager
async def lifespan(_app: FastAPI):
    settings = get_settings()
    settings.storage_path.mkdir(parents=True, exist_ok=True)
    settings.checkpoint_path.parent.mkdir(parents=True, exist_ok=True)
    init_db()
    worker.start()
    try:
        yield
    finally:
        worker.stop()


app = FastAPI(
    title="BioResearch Agent API",
    version="0.1.0",
    description="Local-first biomedical research workflow orchestration API.",
    lifespan=lifespan,
)
settings = get_settings()
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list,
    allow_credentials=False,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
    allow_headers=["Content-Type", "Authorization"],
)

router = APIRouter(prefix="/api")


def _get_project(db: Session, project_id: str) -> Project:
    project = db.get(Project, project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="Project not found.")
    return project


def _get_task(db: Session, task_id: str) -> ResearchTask:
    task = db.get(ResearchTask, task_id)
    if task is None:
        raise HTTPException(status_code=404, detail="Task not found.")
    return task


def _task_out(task: ResearchTask) -> TaskOut:
    return TaskOut.model_validate(task)


def _dataset_out(dataset: Dataset) -> DatasetOut:
    return DatasetOut.model_validate(dataset)


def _safe_result_path(relative_path: str) -> Path:
    try:
        path = resolve_storage_path(relative_path)
    except StorageError as exc:
        raise HTTPException(status_code=400, detail="Invalid result storage path.") from exc
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Result file is missing from storage.")
    return path


@router.get("/health")
def health() -> dict:
    return {
        "status": "ok",
        "service": "bioresearch-agent",
        "version": "0.1.0",
        "python_version": platform.python_version(),
        "worker_active_task": worker.active_task(),
    }


@router.get("/config")
def public_config() -> dict:
    cfg = get_settings()
    return {
        "app_env": cfg.app_env,
        "llm_configured": cfg.llm_configured,
        "llm_provider": cfg.llm_provider,
        "llm_model": cfg.llm_model if cfg.llm_configured else None,
        "galaxy_configured": cfg.galaxy_configured,
        "galaxy_url": cfg.galaxy_url if cfg.galaxy_configured else None,
        "pubmed_enabled": cfg.enable_pubmed,
        "gprofiler_enabled": cfg.enable_gprofiler,
        "reactome_enabled": cfg.enable_reactome,
        "storage_root_configured": True,
        "python_version": sys.version.split()[0],
    }


@router.post("/projects", response_model=ProjectOut, status_code=201)
def create_project(payload: ProjectCreate, db: Session = Depends(get_db)):
    project = Project(
        name=payload.name.strip(),
        description=payload.description,
        organism=payload.organism,
    )
    db.add(project)
    db.commit()
    db.refresh(project)
    return project


@router.get("/projects", response_model=list[ProjectOut])
def list_projects(db: Session = Depends(get_db)):
    return db.execute(select(Project).order_by(Project.updated_at.desc())).scalars().all()


@router.get("/projects/{project_id}", response_model=ProjectOut)
def get_project(project_id: str, db: Session = Depends(get_db)):
    return _get_project(db, project_id)


@router.put("/projects/{project_id}", response_model=ProjectOut)
def update_project(project_id: str, payload: ProjectCreate, db: Session = Depends(get_db)):
    project = _get_project(db, project_id)
    project.name = payload.name.strip()
    project.description = payload.description
    project.organism = payload.organism
    db.commit()
    db.refresh(project)
    return project


@router.delete("/projects/{project_id}", status_code=204)
def delete_project(project_id: str, db: Session = Depends(get_db)):
    project = _get_project(db, project_id)
    active = db.execute(
        select(ResearchTask.id).where(
            ResearchTask.project_id == project_id,
            ResearchTask.task_status.in_(
                ["queued", "running", "resume_pending", "awaiting_approval", "cancel_requested"]
            ),
        )
    ).first()
    if active:
        raise HTTPException(status_code=409, detail="Project has active tasks; cancel or finish them first.")
    storage_dir = safe_child(get_settings().storage_path, "projects", project_id)
    db.delete(project)
    db.commit()
    if storage_dir.exists() and storage_dir.is_dir():
        import shutil

        shutil.rmtree(storage_dir)
    return None


@router.get("/projects/{project_id}/datasets", response_model=list[DatasetOut])
def list_project_datasets(project_id: str, db: Session = Depends(get_db)):
    _get_project(db, project_id)
    return db.execute(
        select(Dataset)
        .where(Dataset.project_id == project_id)
        .order_by(Dataset.created_at.desc())
    ).scalars().all()


@router.post("/projects/{project_id}/datasets", response_model=DatasetOut, status_code=201)
async def upload_dataset(
    project_id: str,
    file: UploadFile = File(...),
    role: str = Form(...),
    db: Session = Depends(get_db),
):
    _get_project(db, project_id)
    if role not in {"counts_matrix", "sample_metadata", "fastq", "reference"}:
        raise HTTPException(
            status_code=422,
            detail="role must be counts_matrix, sample_metadata, fastq, or reference.",
        )
    try:
        stored = await save_upload(project_id, role, file)
    except StorageError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except OSError as exc:
        raise HTTPException(status_code=500, detail="Failed to persist upload.") from exc

    if role == "fastq" and stored["file_type"] != "fastq":
        resolve_storage_path(stored["storage_path"]).unlink(missing_ok=True)
        raise HTTPException(status_code=422, detail="FASTQ role requires a .fastq/.fq file, optionally gzipped.")
    if role in {"counts_matrix", "sample_metadata"} and stored["file_type"] != "matrix":
        resolve_storage_path(stored["storage_path"]).unlink(missing_ok=True)
        raise HTTPException(status_code=422, detail="Matrix and metadata roles require CSV, TSV, or TXT.")

    dataset = Dataset(
        id=stored["id"],
        project_id=project_id,
        file_name=stored["file_name"],
        file_type=stored["file_type"],
        role=role,
        file_size=stored["file_size"],
        sha256=stored["sha256"],
        storage_path=stored["storage_path"],
        metadata_json={},
    )
    db.add(dataset)
    db.commit()
    db.refresh(dataset)
    return dataset


@router.get("/datasets/{dataset_id}", response_model=DatasetOut)
def get_dataset(dataset_id: str, db: Session = Depends(get_db)):
    dataset = db.get(Dataset, dataset_id)
    if dataset is None:
        raise HTTPException(status_code=404, detail="Dataset not found.")
    return dataset


@router.post("/tasks", response_model=TaskOut, status_code=202)
def create_task(payload: TaskCreate, db: Session = Depends(get_db)):
    _get_project(db, payload.project_id)
    dataset_ids = set(
        filter(
            None,
            [
                payload.counts_dataset_id,
                payload.metadata_dataset_id,
                *payload.fastq_dataset_ids,
            ],
        )
    )
    datasets = db.execute(
        select(Dataset).where(
            Dataset.id.in_(dataset_ids),
            Dataset.project_id == payload.project_id,
        )
    ).scalars().all() if dataset_ids else []
    by_id = {item.id: item for item in datasets}
    if set(by_id) != dataset_ids:
        raise HTTPException(status_code=422, detail="One or more datasets do not belong to this project.")
    if payload.input_type == "count_matrix":
        if by_id[payload.counts_dataset_id].role != "counts_matrix":
            raise HTTPException(status_code=422, detail="counts_dataset_id must reference a counts_matrix dataset.")
        if by_id[payload.metadata_dataset_id].role != "sample_metadata":
            raise HTTPException(status_code=422, detail="metadata_dataset_id must reference sample_metadata.")
    else:
        if any(by_id[item].role != "fastq" for item in payload.fastq_dataset_ids):
            raise HTTPException(status_code=422, detail="Every fastq_dataset_id must reference a FASTQ dataset.")
        if by_id[payload.metadata_dataset_id].role != "sample_metadata":
            raise HTTPException(status_code=422, detail="FASTQ metadata_dataset_id must reference sample_metadata.")

    task = ResearchTask(
        project_id=payload.project_id,
        task_name=payload.task_name,
        research_question=payload.research_question,
        input_type=payload.input_type,
        counts_dataset_id=payload.counts_dataset_id,
        metadata_dataset_id=payload.metadata_dataset_id,
        fastq_dataset_ids=payload.fastq_dataset_ids,
        organism=payload.organism,
        analysis_config=payload.analysis_config.model_dump() if payload.analysis_config else {},
        task_status="queued",
        current_stage="queued",
    )
    db.add(task)
    db.commit()
    db.refresh(task)
    return _task_out(task)


@router.get("/tasks", response_model=list[TaskOut])
def list_tasks(
    project_id: str | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
    db: Session = Depends(get_db),
):
    query = select(ResearchTask).order_by(ResearchTask.created_at.desc()).limit(limit)
    if project_id:
        query = query.where(ResearchTask.project_id == project_id)
    return [_task_out(item) for item in db.execute(query).scalars().all()]


@router.get("/tasks/{task_id}", response_model=TaskOut)
def get_task(task_id: str, db: Session = Depends(get_db)):
    return _task_out(_get_task(db, task_id))


@router.post("/tasks/{task_id}/approve", response_model=TaskOut)
def approve_task(task_id: str, payload: ApprovalRequest, db: Session = Depends(get_db)):
    task = _get_task(db, task_id)
    if task.task_status != "awaiting_approval":
        raise HTTPException(status_code=409, detail="Task is not waiting for research-plan approval.")
    task.approval_response = {
        "approved": payload.approved,
        "comment": payload.comment,
        "responded_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    task.approval_status = "approved" if payload.approved else "rejected"
    task.task_status = "resume_pending"
    task.current_stage = "resuming"
    db.commit()
    db.refresh(task)
    return _task_out(task)


@router.post("/tasks/{task_id}/reject", response_model=TaskOut)
def reject_task(task_id: str, payload: ApprovalRequest, db: Session = Depends(get_db)):
    if payload.approved:
        raise HTTPException(status_code=422, detail="Reject endpoint requires approved=false.")
    return approve_task(task_id, payload, db)


@router.post("/tasks/{task_id}/retry", response_model=TaskOut, status_code=202)
def retry_task(task_id: str, db: Session = Depends(get_db)):
    source = _get_task(db, task_id)
    if source.task_status not in {"interrupted", "failed"}:
        raise HTTPException(
            status_code=409,
            detail="Only interrupted or failed tasks can be retried manually.",
        )
    if source.input_type != "count_matrix":
        raise HTTPException(
            status_code=409,
            detail="The current manual retry path is limited to local Count Matrix tasks.",
        )
    required_ids = {source.counts_dataset_id, source.metadata_dataset_id}
    if None in required_ids:
        raise HTTPException(
            status_code=409,
            detail="The original task no longer has both required dataset references.",
        )
    datasets = db.execute(
        select(Dataset).where(
            Dataset.id.in_(required_ids),
            Dataset.project_id == source.project_id,
        )
    ).scalars().all()
    if {item.id for item in datasets} != required_ids:
        raise HTTPException(
            status_code=409,
            detail="One or more source datasets are missing or no longer belong to this project.",
        )

    retry = ResearchTask(
        project_id=source.project_id,
        task_name=(source.task_name[:192] + " (retry)"),
        research_question=source.research_question,
        input_type="count_matrix",
        counts_dataset_id=source.counts_dataset_id,
        metadata_dataset_id=source.metadata_dataset_id,
        fastq_dataset_ids=[],
        organism=source.organism,
        analysis_config=dict(source.analysis_config or {}),
        task_status="queued",
        current_stage="queued",
        approval_status="not_required",
    )
    db.add(retry)
    db.flush()
    db.add(
        AgentEvent(
            task_id=retry.id,
            agent_name="SupervisorAgent",
            event_type="task_retry_created",
            input_summary={"source_task_id": source.id, "source_status": source.task_status},
            output_summary={"new_task_id": retry.id, "automatic_replay": False},
            status="queued",
        )
    )
    db.commit()
    db.refresh(retry)
    return _task_out(retry)


@router.post("/tasks/{task_id}/cancel", response_model=TaskOut)
def cancel_task(task_id: str, db: Session = Depends(get_db)):
    task = _get_task(db, task_id)
    if task.task_status in {
        "succeeded", "completed_with_review_issues", "failed", "blocked", "rejected",
        "cancelled", "config_required", "workflow_mapping_required", "interrupted",
    }:
        raise HTTPException(status_code=409, detail=f"Task is already terminal: {task.task_status}.")
    previous_status = task.task_status
    immediate = previous_status in {"queued", "awaiting_approval", "resume_pending"}
    if immediate:
        task.task_status = "cancelled"
        task.current_stage = "cancelled"
        task.error_message = "Cancelled before analysis execution."
    else:
        task.task_status = "cancel_requested"
        task.current_stage = "cancellation_requested"
    db.add(
        AgentEvent(
            task_id=task.id,
            agent_name="SupervisorAgent",
            event_type="task_cancelled" if immediate else "task_cancellation_requested",
            input_summary={"previous_status": previous_status},
            output_summary={"new_status": task.task_status},
            status="cancelled" if immediate else "requested",
        )
    )
    db.commit()
    db.refresh(task)
    return _task_out(task)


def _events_after(task_id: str, last_id: str | None, limit: int = 200) -> list[AgentEvent]:
    db = SessionLocal()
    try:
        query = select(AgentEvent).where(AgentEvent.task_id == task_id).order_by(AgentEvent.created_at.asc())
        events = db.execute(query).scalars().all()
        if last_id:
            ids = [event.id for event in events]
            if last_id in ids:
                events = events[ids.index(last_id) + 1 :]
        return events[:limit]
    finally:
        db.close()


@router.get("/tasks/{task_id}/events", response_model=list[EventOut])
def get_events(
    task_id: str,
    limit: int = Query(default=200, ge=1, le=1000),
    db: Session = Depends(get_db),
):
    _get_task(db, task_id)
    return db.execute(
        select(AgentEvent)
        .where(AgentEvent.task_id == task_id)
        .order_by(AgentEvent.created_at.asc())
        .limit(limit)
    ).scalars().all()


@router.get("/tasks/{task_id}/agents")
def get_agent_summary(task_id: str, db: Session = Depends(get_db)):
    _get_task(db, task_id)
    rows = db.execute(
        select(AgentEvent).where(AgentEvent.task_id == task_id)
        .order_by(AgentEvent.created_at.asc())
    ).scalars().all()
    latest: dict[str, dict] = {}
    for event in rows:
        latest[event.agent_name] = {
            "agent_name": event.agent_name,
            "last_event": event.event_type,
            "status": event.status,
            "updated_at": event.created_at,
        }
    return list(latest.values())


@router.get("/tasks/{task_id}/logs", response_model=list[EventOut])
def get_task_logs(task_id: str, db: Session = Depends(get_db)):
    return get_events(task_id, 1000, db)


@router.get("/tasks/{task_id}/events/stream")
async def stream_events(task_id: str):
    db = SessionLocal()
    try:
        _get_task(db, task_id)
    finally:
        db.close()

    async def generate() -> AsyncIterator[str]:
        last_id: str | None = None
        last_heartbeat = time.monotonic()
        while True:
            events = await asyncio.to_thread(_events_after, task_id, last_id)
            for event in events:
                payload = EventOut.model_validate(event).model_dump(mode="json")
                yield f"id: {event.id}\nevent: agent_event\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"
                last_id = event.id
            db2 = SessionLocal()
            try:
                current = db2.get(ResearchTask, task_id)
                status = current.task_status if current else "missing"
            finally:
                db2.close()
            if status in {
                "succeeded", "completed_with_review_issues", "failed", "blocked",
                "rejected", "cancelled", "config_required", "workflow_mapping_required",
                "interrupted",
            }:
                yield "event: stream_end\ndata: {}\n\n"
                break
            if time.monotonic() - last_heartbeat > 15:
                yield ": heartbeat\n\n"
                last_heartbeat = time.monotonic()
            await asyncio.sleep(1)

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.get("/tasks/{task_id}/results")
def get_results(task_id: str, db: Session = Depends(get_db)):
    _get_task(db, task_id)
    records = db.execute(
        select(AnalysisResult)
        .where(AnalysisResult.task_id == task_id)
        .order_by(AnalysisResult.created_at.asc())
    ).scalars().all()
    return [
        {
            "id": item.id,
            "result_type": item.result_type,
            "metadata": item.metadata_json,
            "created_at": item.created_at,
            "download_url": f"/api/tasks/{task_id}/results/{item.result_type}/download",
        }
        for item in records
    ]


@router.get("/tasks/{task_id}/results/table")
def get_result_table(
    task_id: str,
    result_type: str = Query(default="differential_expression"),
    search: str = Query(default="", max_length=200),
    sort_by: str = Query(default="padj", max_length=80),
    descending: bool = Query(default=False),
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=500),
    db: Session = Depends(get_db),
):
    _get_task(db, task_id)
    result = db.execute(
        select(AnalysisResult).where(
            AnalysisResult.task_id == task_id,
            AnalysisResult.result_type == result_type,
        )
    ).scalar_one_or_none()
    if result is None:
        raise HTTPException(status_code=404, detail="Requested result type does not exist.")
    path = _safe_result_path(result.file_path)
    if path.suffix.lower() != ".csv":
        raise HTTPException(status_code=415, detail="Requested result is not a CSV table.")
    import pandas as pd

    frame = pd.read_csv(path)
    if search:
        mask = frame.astype(str).apply(
            lambda column: column.str.contains(search, case=False, regex=False, na=False)
        ).any(axis=1)
        frame = frame.loc[mask]
    if sort_by in frame.columns:
        frame = frame.sort_values(sort_by, ascending=not descending, na_position="last")
    total = len(frame)
    page = frame.iloc[offset : offset + limit].copy()
    page = page.astype(object).where(pd.notna(page), None)
    records = json.loads(page.to_json(orient="records", force_ascii=False))
    return {
        "result_type": result_type,
        "total": total,
        "offset": offset,
        "limit": limit,
        "columns": [str(column) for column in frame.columns],
        "rows": records,
    }


@router.get("/tasks/{task_id}/results/{result_type}/download")
def download_result(task_id: str, result_type: str, db: Session = Depends(get_db)):
    _get_task(db, task_id)
    result = db.execute(
        select(AnalysisResult).where(
            AnalysisResult.task_id == task_id,
            AnalysisResult.result_type == result_type,
        )
    ).scalar_one_or_none()
    if result is None:
        raise HTTPException(status_code=404, detail="Requested result type does not exist.")
    path = _safe_result_path(result.file_path)
    return FileResponse(path, filename=path.name)


@router.get("/tasks/{task_id}/evidence")
def get_evidence(task_id: str, db: Session = Depends(get_db)):
    _get_task(db, task_id)
    rows = db.execute(
        select(EvidenceRecord)
        .where(EvidenceRecord.task_id == task_id)
        .order_by(EvidenceRecord.created_at.desc())
    ).scalars().all()
    return [
        {
            "id": item.id,
            "evidence_type": item.evidence_type,
            "source_id": item.source_id,
            "source_url": item.source_url,
            "title": item.title,
            "summary": item.summary,
            "metadata": item.evidence_metadata,
            "created_at": item.created_at,
        }
        for item in rows
    ]


@router.get("/tasks/{task_id}/report")
def get_report(task_id: str, db: Session = Depends(get_db)):
    _get_task(db, task_id)
    result = db.execute(
        select(AnalysisResult).where(
            AnalysisResult.task_id == task_id,
            AnalysisResult.result_type == "research_report",
        )
    ).scalar_one_or_none()
    if result is None:
        raise HTTPException(status_code=404, detail="Report is not available yet.")
    path = _safe_result_path(result.file_path)
    return FileResponse(path, media_type="text/markdown; charset=utf-8", filename="research_report.md")


@router.get("/integrations/galaxy/connection")
def galaxy_connection():
    try:
        return check_galaxy_connection()
    except GalaxyConfigurationError as exc:
        return {"connected": False, "configured": False, "reason": str(exc)}


@router.get("/integrations/galaxy/workflows")
def galaxy_workflows():
    try:
        return {"configured": True, "workflows": get_galaxy_workflows()}
    except GalaxyConfigurationError as exc:
        return {"configured": False, "workflows": [], "reason": str(exc)}


@router.get("/integrations/galaxy/workflows/{workflow_id}")
def galaxy_workflow_detail(workflow_id: str):
    try:
        return validate_galaxy_workflow(workflow_id)
    except GalaxyConfigurationError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"Galaxy workflow validation failed: {type(exc).__name__}") from exc


app.include_router(router)


@app.get("/")
def root():
    return {
        "service": "BioResearch Agent",
        "docs": "/docs",
        "api_prefix": "/api",
    }
