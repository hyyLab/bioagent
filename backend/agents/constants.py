"""Canonical agent identifiers and workflow stages."""

SUPERVISOR = "SupervisorAgent"
PLANNER = "ResearchPlannerAgent"
DATA_QC = "DataQCAgent"
WORKFLOW = "WorkflowExecutionAgent"
EVIDENCE = "BiologyEvidenceAgent"
REVIEWER = "ScientificReviewerAgent"
REPORT = "ReportGenerator"

SPECIALISTS = (PLANNER, DATA_QC, WORKFLOW, EVIDENCE, REVIEWER)

AGENTS = (SUPERVISOR,) + SPECIALISTS

STAGES = (
    "created", "queued", "planning", "data_inspection", "awaiting_user_input",
    "awaiting_plan_approval", "awaiting_upload_authorization", "workflow_execution",
    "differential_analysis", "biology_evidence", "scientific_review",
    "report_generation", "completed", "failed", "cancelled",
)
