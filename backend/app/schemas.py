"""Pydantic schemas: API request/response models + structured ResearchPlan."""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


# ---------------------------------------------------------------------------
# Research plan (structured output of Research Planner Agent)
# ---------------------------------------------------------------------------

class Comparison(BaseModel):
    control: str = ""
    treatment: str = ""


class ResearchPlan(BaseModel):
    """Structured research plan. No field may be invented: unknown -> null + missing_information."""
    research_goal: str = ""
    organism: str | None = None
    experiment_type: str | None = None  # Bulk RNA-seq / ...
    comparison: Comparison = Comparison()
    analysis_tasks: list[str] = Field(default_factory=list)
    data_input_type: str | None = None  # FASTQ | count_matrix | unknown
    batch_correction: bool | None = None
    batch_column: str | None = None
    missing_information: list[str] = Field(default_factory=list)
    clarifying_questions: list[str] = Field(default_factory=list)
    method_rationale: list[str] = Field(default_factory=list)
    requires_user_confirmation: bool = True
    source_mode: Literal["llm", "deterministic"] = "deterministic"


class PlanApproval(BaseModel):
    decision: Literal["approved", "rejected"]
    comment: str = ""
    approved_by: str = "user"
    edited_plan: dict | None = None


class UploadAuthorization(BaseModel):
    decision: Literal["authorized", "denied"]
    target_url: str
    file_names: list[str] = Field(default_factory=list)
    authorized_by: str = "user"
    note: str = ""


# ---------------------------------------------------------------------------
# API requests
# ---------------------------------------------------------------------------

class ProjectCreate(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    description: str = ""
    organism: str = ""


class ProjectUpdate(BaseModel):
    name: str | None = None
    description: str | None = None
    organism: str | None = None


class TaskCreate(BaseModel):
    project_id: str
    research_question: str = Field(min_length=4)
    task_name: str = ""
    dataset_ids: list[str] = Field(default_factory=list)
    group_column: str = "condition"
    control_label: str = "control"
    treatment_label: str = "treatment"
    batch_column: str = ""
    padj_threshold: float = 0.05
    lfc_threshold: float = 1.0


class TaskInputAnswer(BaseModel):
    answer: str = Field(min_length=1)
    extra: dict[str, Any] = Field(default_factory=dict)


# ---------------------------------------------------------------------------
# API responses (lightweight)
# ---------------------------------------------------------------------------

class DatasetOut(BaseModel):
    id: str
    project_id: str
    file_name: str
    file_type: str
    file_size: int
    sha256: str
    organism: str
    metadata: dict = Field(default_factory=dict)
    created_at: str = ""

    class Config:
        from_attributes = True


class TaskOut(BaseModel):
    id: str
    project_id: str
    task_name: str
    research_question: str
    task_status: str
    current_stage: str
    research_plan: dict = Field(default_factory=dict)
    analysis_config: dict = Field(default_factory=dict)
    needs_user_input: dict = Field(default_factory=dict)
    approval: dict = Field(default_factory=dict)
    upload_authorization: dict = Field(default_factory=dict)
    error_message: str = ""
    created_at: str = ""
    updated_at: str = ""


class AgentEventOut(BaseModel):
    id: int
    task_id: str
    agent_name: str
    event_type: str
    tool_name: str
    input_summary: dict = Field(default_factory=dict)
    output_summary: dict = Field(default_factory=dict)
    status: str
    duration_ms: float
    created_at: str
