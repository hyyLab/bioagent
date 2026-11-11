from __future__ import annotations

import pytest
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import Session

from fastapi import HTTPException

from bioresearch.api import retry_task
from bioresearch.db import Base
from bioresearch.models import AgentEvent, Dataset, Project, ResearchTask


def _make_session():
    engine = create_engine("sqlite:///:memory:")
    event.listen(
        engine,
        "connect",
        lambda connection, _record: connection.execute("PRAGMA foreign_keys=ON"),
    )
    Base.metadata.create_all(engine)
    return engine, Session(engine)


def _create_retryable_task(db: Session, status: str, input_type: str = "count_matrix"):
    project = Project(name="retry-test", description="", organism="hsapiens")
    db.add(project)
    db.flush()

    counts = Dataset(
        project_id=project.id,
        file_name="counts.csv",
        file_type="matrix",
        role="counts_matrix",
        file_size=10,
        sha256="a" * 64,
        storage_path="projects/p/datasets/counts.csv",
    )
    metadata = Dataset(
        project_id=project.id,
        file_name="metadata.csv",
        file_type="matrix",
        role="sample_metadata",
        file_size=10,
        sha256="b" * 64,
        storage_path="projects/p/datasets/metadata.csv",
    )
    db.add_all([counts, metadata])
    db.flush()

    task = ResearchTask(
        project_id=project.id,
        task_name="analysis",
        research_question="Compare treatment and control in a test study.",
        input_type=input_type,
        counts_dataset_id=counts.id,
        metadata_dataset_id=metadata.id,
        analysis_config={
            "control_group": "Control",
            "treatment_group": "Treated",
            "counts_kind": "raw_counts",
            "raw_counts_provenance_confirmed": True,
        },
        task_status=status,
        current_stage=status,
    )
    db.add(task)
    db.commit()
    db.refresh(task)
    return task, counts, metadata


@pytest.mark.parametrize("status", ["failed", "interrupted"])
def test_retry_creates_a_new_count_matrix_task(status):
    engine, db = _make_session()
    try:
        source, counts, metadata = _create_retryable_task(db, status)
        retried = retry_task(source.id, db)

        assert retried.id != source.id
        assert retried.task_status == "queued"

        persisted_retry = db.get(ResearchTask, retried.id)
        assert persisted_retry is not None
        assert persisted_retry.counts_dataset_id == counts.id
        assert persisted_retry.metadata_dataset_id == metadata.id
        assert persisted_retry.analysis_config["control_group"] == "Control"

        retry_event = db.execute(
            select(AgentEvent).where(
                AgentEvent.task_id == retried.id,
                AgentEvent.event_type == "task_retry_created",
            )
        ).scalar_one()
        assert retry_event.input_summary["source_task_id"] == source.id
    finally:
        db.close()
        engine.dispose()


def test_retry_rejects_non_terminal_tasks():
    engine, db = _make_session()
    try:
        source, _, _ = _create_retryable_task(db, "running")
        with pytest.raises(HTTPException) as error:
            retry_task(source.id, db)
        assert error.value.status_code == 409
    finally:
        db.close()
        engine.dispose()


def test_retry_rejects_fastq_tasks():
    engine, db = _make_session()
    try:
        source, _, _ = _create_retryable_task(db, "failed", input_type="fastq")
        with pytest.raises(HTTPException) as error:
            retry_task(source.id, db)
        assert error.value.status_code == 409
    finally:
        db.close()
        engine.dispose()
