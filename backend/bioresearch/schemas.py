from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class ProjectCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=10000)
    organism: str | None = Field(default=None, max_length=100)

    @field_validator("name")
    @classmethod
    def trim_project_name(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("Project name cannot be empty.")
        return normalized


class ProjectOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    name: str
    description: str
    organism: str | None
    created_at: datetime
    updated_at: datetime


class DatasetOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    project_id: str
    file_name: str
    file_type: str
    role: str
    file_size: int
    sha256: str
    metadata_json: dict
    created_at: datetime


class AnalysisConfig(BaseModel):
    sample_id_column: str = Field(default="sample_id", min_length=1, max_length=100)
    condition_column: str = Field(default="condition", min_length=1, max_length=100)
    control_group: str = Field(min_length=1, max_length=100)
    treatment_group: str = Field(min_length=1, max_length=100)
    batch_column: str | None = Field(default=None, max_length=100)

    @field_validator("sample_id_column", "condition_column", "control_group", "treatment_group")
    @classmethod
    def trim_required_labels(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("Column and group names cannot be empty.")
        return normalized

    @field_validator("batch_column")
    @classmethod
    def trim_optional_batch_column(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return value.strip() or None
    counts_kind: Literal["raw_counts", "tpm", "fpkm", "salmon_quant", "unknown"] = "unknown"
    raw_counts_provenance_confirmed: bool = False
    matrix_orientation: Literal["genes_by_samples", "samples_by_genes"] = "genes_by_samples"
    alpha: float = Field(default=0.05, gt=0, lt=1)
    min_abs_log2_fold_change: float = Field(default=1.0, ge=0)
    min_count: int = Field(default=10, ge=0)
    min_samples: int = Field(default=2, ge=2, le=1000)

    @model_validator(mode="after")
    def distinct_groups(self) -> "AnalysisConfig":
        if self.control_group == self.treatment_group:
            raise ValueError("Control and treatment groups must be different.")
        return self


class TaskCreate(BaseModel):
    project_id: str
    task_name: str = Field(default="Bulk RNA-seq analysis", min_length=1, max_length=200)
    research_question: str = Field(min_length=10, max_length=10000)

    @field_validator("task_name")
    @classmethod
    def trim_task_name(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized:
            raise ValueError("Task name cannot be empty.")
        return normalized

    @field_validator("research_question")
    @classmethod
    def trim_research_question(cls, value: str) -> str:
        normalized = value.strip()
        if len(normalized) < 10:
            raise ValueError("Research question must contain at least 10 non-whitespace characters.")
        return normalized
    input_type: Literal["count_matrix", "fastq"] = "count_matrix"
    counts_dataset_id: str | None = None
    metadata_dataset_id: str | None = None
    fastq_dataset_ids: list[str] = Field(default_factory=list, max_length=200)
    organism: Literal["hsapiens", "mmusculus"] = "hsapiens"
    analysis_config: AnalysisConfig | None = None

    @model_validator(mode="after")
    def validate_inputs(self) -> "TaskCreate":
        if self.input_type == "count_matrix":
            if not self.counts_dataset_id or not self.metadata_dataset_id:
                raise ValueError("Count matrix tasks require counts_dataset_id and metadata_dataset_id.")
            if self.analysis_config is None:
                raise ValueError("analysis_config is required for count matrix tasks.")
        if self.input_type == "fastq":
            if not self.fastq_dataset_ids:
                raise ValueError("FASTQ tasks require at least one uploaded FASTQ dataset.")
            if not self.metadata_dataset_id:
                raise ValueError("FASTQ tasks require a sample metadata dataset.")
            if len(set(self.fastq_dataset_ids)) != len(self.fastq_dataset_ids):
                raise ValueError("FASTQ dataset IDs must be unique.")
        return self


class TaskOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    project_id: str
    task_name: str
    research_question: str
    input_type: str
    task_status: str
    current_stage: str
    organism: str | None
    research_plan: dict
    qc_report: dict
    review_result: dict
    approval_status: str
    error_message: str | None
    created_at: datetime
    updated_at: datetime


class ApprovalRequest(BaseModel):
    approved: bool
    comment: str = Field(default="", max_length=5000)


class ClarificationRequest(BaseModel):
    organism: Literal["hsapiens", "mmusculus"] | None = None
    analysis_config: AnalysisConfig | None = None


class EventOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    task_id: str
    agent_name: str
    event_type: str
    tool_name: str | None
    input_summary: dict
    output_summary: dict
    status: str
    duration_ms: int | None
    created_at: datetime
