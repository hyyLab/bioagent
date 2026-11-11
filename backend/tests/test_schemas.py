from __future__ import annotations

import pytest
from pydantic import ValidationError

from bioresearch.schemas import AnalysisConfig, ProjectCreate, TaskCreate


def test_analysis_design_labels_are_trimmed():
    config = AnalysisConfig(
        control_group=" Control ",
        treatment_group=" Treated ",
        batch_column=" batch ",
    )

    assert config.control_group == "Control"
    assert config.treatment_group == "Treated"
    assert config.batch_column == "batch"


def test_control_and_treatment_are_compared_after_trimming():
    with pytest.raises(ValidationError, match="different"):
        AnalysisConfig(
            control_group="Control",
            treatment_group=" Control ",
        )


def test_project_name_cannot_be_whitespace():
    with pytest.raises(ValidationError, match="cannot be empty"):
        ProjectCreate(name="   ")


def test_research_question_cannot_be_whitespace():
    with pytest.raises(ValidationError, match="non-whitespace"):
        TaskCreate(
            project_id="project-id",
            task_name="test",
            research_question="          ",
            input_type="count_matrix",
            counts_dataset_id="counts-id",
            metadata_dataset_id="metadata-id",
            analysis_config=AnalysisConfig(
                control_group="Control",
                treatment_group="Treated",
            ),
        )



def test_fastq_task_requires_sample_metadata():
    with pytest.raises(ValidationError, match="sample metadata"):
        TaskCreate(
            project_id="project-id",
            task_name="FASTQ preflight",
            research_question="Validate these sequencing files.",
            input_type="fastq",
            fastq_dataset_ids=["fastq-id"],
        )


def test_fastq_task_accepts_fastq_files_with_sample_metadata():
    task = TaskCreate(
        project_id="project-id",
        task_name="FASTQ preflight",
        research_question="Validate these sequencing files.",
        input_type="fastq",
        fastq_dataset_ids=["fastq-id"],
        metadata_dataset_id="metadata-id",
    )

    assert task.fastq_dataset_ids == ["fastq-id"]
    assert task.metadata_dataset_id == "metadata-id"



def test_fastq_task_rejects_duplicate_dataset_ids():
    with pytest.raises(ValidationError, match="must be unique"):
        TaskCreate(
            project_id="project-id",
            task_name="FASTQ preflight",
            research_question="Validate these sequencing files.",
            input_type="fastq",
            fastq_dataset_ids=["fastq-id", "fastq-id"],
            metadata_dataset_id="metadata-id",
        )
