from __future__ import annotations

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import Session

from bioresearch.api import create_task
from bioresearch.db import Base
from bioresearch.models import Dataset, Project, ResearchTask
from bioresearch.schemas import TaskCreate


def _session():
    engine = create_engine("sqlite:///:memory:")
    event.listen(
        engine,
        "connect",
        lambda connection, _record: connection.execute("PRAGMA foreign_keys=ON"),
    )
    Base.metadata.create_all(engine)
    return engine, Session(engine)


def _dataset(db: Session, project_id: str, role: str, name: str) -> Dataset:
    dataset = Dataset(
        project_id=project_id,
        file_name=name,
        file_type="fastq" if role == "fastq" else "matrix",
        role=role,
        file_size=100,
        sha256=("d" if role == "fastq" else "e") * 64,
        storage_path=f"projects/{project_id}/datasets/{name}",
    )
    db.add(dataset)
    db.flush()
    return dataset


def test_create_fastq_task_requires_and_links_metadata_dataset():
    engine, db = _session()
    try:
        project = Project(name="FASTQ API test", description="", organism="hsapiens")
        db.add(project)
        db.flush()
        fastq = _dataset(db, project.id, "fastq", "SampleA_R1.fastq.gz")
        metadata = _dataset(db, project.id, "sample_metadata", "samples.csv")
        db.commit()

        payload = TaskCreate(
            project_id=project.id,
            task_name="FASTQ preflight",
            research_question="Validate local FASTQ files and sample metadata.",
            input_type="fastq",
            fastq_dataset_ids=[fastq.id],
            metadata_dataset_id=metadata.id,
        )
        result = create_task(payload, db)

        saved = db.get(ResearchTask, result.id)
        assert saved is not None
        assert saved.fastq_dataset_ids == [fastq.id]
        assert saved.metadata_dataset_id == metadata.id
        assert saved.task_status == "queued"
    finally:
        db.close()
        engine.dispose()


def test_create_fastq_task_rejects_wrong_metadata_dataset_role():
    engine, db = _session()
    try:
        project = Project(name="FASTQ role test", description="", organism="hsapiens")
        db.add(project)
        db.flush()
        fastq = _dataset(db, project.id, "fastq", "SampleA_R1.fastq.gz")
        wrong_metadata = _dataset(db, project.id, "reference", "reference.fa")
        db.commit()

        payload = TaskCreate(
            project_id=project.id,
            task_name="FASTQ preflight",
            research_question="Validate local FASTQ files and sample metadata.",
            input_type="fastq",
            fastq_dataset_ids=[fastq.id],
            metadata_dataset_id=wrong_metadata.id,
        )
        with pytest.raises(HTTPException) as error:
            create_task(payload, db)
        assert error.value.status_code == 422
        assert "sample_metadata" in error.value.detail
        assert db.execute(select(ResearchTask)).scalars().all() == []
    finally:
        db.close()
        engine.dispose()
