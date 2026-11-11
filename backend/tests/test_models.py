from __future__ import annotations

from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import Session

from bioresearch.db import Base
from bioresearch.models import Dataset, Project, ResearchTask


def test_deleting_dataset_nulls_task_dataset_references():
    engine = create_engine("sqlite:///:memory:")
    event.listen(
        engine,
        "connect",
        lambda connection, _record: connection.execute("PRAGMA foreign_keys=ON"),
    )
    Base.metadata.create_all(engine)

    with Session(engine) as db:
        project = Project(name="test", description="", organism="hsapiens")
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
            task_name="test",
            research_question="Compare groups in a test study.",
            input_type="count_matrix",
            counts_dataset_id=counts.id,
            metadata_dataset_id=metadata.id,
        )
        db.add(task)
        db.commit()

        db.delete(counts)
        db.commit()
        db.refresh(task)

        assert task.counts_dataset_id is None
        assert task.metadata_dataset_id == metadata.id

    engine.dispose()


def test_deleting_project_cascades_project_tasks_and_datasets():
    engine = create_engine("sqlite:///:memory:")
    event.listen(
        engine,
        "connect",
        lambda connection, _record: connection.execute("PRAGMA foreign_keys=ON"),
    )
    Base.metadata.create_all(engine)

    with Session(engine) as db:
        project = Project(name="test", description="", organism="hsapiens")
        db.add(project)
        db.flush()

        dataset = Dataset(
            project_id=project.id,
            file_name="counts.csv",
            file_type="matrix",
            role="counts_matrix",
            file_size=10,
            sha256="c" * 64,
            storage_path="projects/p/datasets/counts.csv",
        )
        db.add(dataset)
        db.flush()

        task = ResearchTask(
            project_id=project.id,
            task_name="test",
            research_question="Compare groups in a test study.",
            input_type="count_matrix",
            counts_dataset_id=dataset.id,
        )
        db.add(task)
        db.commit()

        db.delete(project)
        db.commit()

        assert db.execute(select(Project)).scalars().all() == []
        assert db.execute(select(Dataset)).scalars().all() == []
        assert db.execute(select(ResearchTask)).scalars().all() == []

    engine.dispose()
