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
