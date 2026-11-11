"""SQLAlchemy ORM models - all tables required by the spec."""
from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import (
    JSON,
    BigInteger,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Project(Base):
    __tablename__ = "projects"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    description: Mapped[str] = mapped_column(Text, default="")
    organism: Mapped[str] = mapped_column(String(100), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)

    datasets: Mapped[list["Dataset"]] = relationship(back_populates="project", cascade="all,delete-orphan")
    tasks: Mapped[list["ResearchTask"]] = relationship(back_populates="project", cascade="all,delete-orphan")


class Dataset(Base):
    __tablename__ = "datasets"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id"), index=True)
    file_name: Mapped[str] = mapped_column(String(300))
    file_type: Mapped[str] = mapped_column(String(40))  # fastq | count_matrix | metadata | fastq_r2
    file_size: Mapped[int] = mapped_column(BigInteger, default=0)
    sha256: Mapped[str] = mapped_column(String(64), default="")
    storage_path: Mapped[str] = mapped_column(String(500))  # relative to storage root
    organism: Mapped[str] = mapped_column(String(100), default="")
    metadata_json: Mapped[dict] = mapped_column("metadata", JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    project: Mapped[Project] = relationship(back_populates="datasets")


class ResearchTask(Base):
    __tablename__ = "research_tasks"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id"), index=True)
    task_name: Mapped[str] = mapped_column(String(300), default="")
    research_question: Mapped[str] = mapped_column(Text, default="")
    task_status: Mapped[str] = mapped_column(String(30), default="queued", index=True)
    # queued|running|waiting_approval|waiting_user|waiting_upload_auth|completed|failed|cancelled
    current_stage: Mapped[str] = mapped_column(String(60), default="")
    research_plan: Mapped[dict] = mapped_column(JSON, default=dict)
    analysis_config: Mapped[dict] = mapped_column(JSON, default=dict)
    needs_user_input: Mapped[dict] = mapped_column(JSON, default=dict)
    approval: Mapped[dict] = mapped_column(JSON, default=dict)   # plan approval record
    upload_authorization: Mapped[dict] = mapped_column(JSON, default=dict)
    error_message: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)

    project: Mapped[Project] = relationship(back_populates="tasks")


class AgentEvent(Base):
    __tablename__ = "agent_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    task_id: Mapped[str] = mapped_column(String(40), ForeignKey("research_tasks.id"), index=True)
    agent_name: Mapped[str] = mapped_column(String(60))
    event_type: Mapped[str] = mapped_column(String(40))
    # agent_start|agent_thought|tool_call|tool_result|agent_handoff|human_approval|agent_completed|agent_failed
    tool_name: Mapped[str] = mapped_column(String(80), default="")
    input_summary: Mapped[dict] = mapped_column(JSON, default=dict)
    output_summary: Mapped[dict] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(20), default="success")
    duration_ms: Mapped[float] = mapped_column(Float, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class PipelineRun(Base):
    __tablename__ = "pipeline_runs"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    task_id: Mapped[str] = mapped_column(String(40), ForeignKey("research_tasks.id"), index=True)
    pipeline_type: Mapped[str] = mapped_column(String(30))  # galaxy_fastq | local_counts
    remote_provider: Mapped[str] = mapped_column(String(60), default="")
    remote_history_id: Mapped[str] = mapped_column(String(80), default="")
    workflow_id: Mapped[str] = mapped_column(String(80), default="")
    invocation_id: Mapped[str] = mapped_column(String(80), default="")
    status: Mapped[str] = mapped_column(String(30), default="pending")
    # pending|uploading|running|ok|error|cancelled|config_required
    output_manifest: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)


class AnalysisResult(Base):
    __tablename__ = "analysis_results"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    task_id: Mapped[str] = mapped_column(String(40), ForeignKey("research_tasks.id"), index=True)
    result_type: Mapped[str] = mapped_column(String(60), index=True)
    file_path: Mapped[str] = mapped_column(String(500))
    result_metadata: Mapped[dict] = mapped_column("metadata", JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class EvidenceRecord(Base):
    __tablename__ = "evidence_records"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    task_id: Mapped[str] = mapped_column(String(40), ForeignKey("research_tasks.id"), index=True)
    evidence_type: Mapped[str] = mapped_column(String(40), index=True)
    # pathway | literature | supporting | contradictory | gene
    source_id: Mapped[str] = mapped_column(String(120), default="")  # PMID / pathway id
    source_url: Mapped[str] = mapped_column(String(500), default="")
    title: Mapped[str] = mapped_column(String(600), default="")
    summary: Mapped[str] = mapped_column(Text, default="")
    evidence_metadata: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Report(Base):
    __tablename__ = "reports"

    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    task_id: Mapped[str] = mapped_column(String(40), ForeignKey("research_tasks.id"), index=True)
    report_type: Mapped[str] = mapped_column(String(20))  # markdown | html | pdf
    report_path: Mapped[str] = mapped_column(String(500))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
