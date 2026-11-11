export type Project = {
  id: string;
  name: string;
  description: string;
  organism: string | null;
  created_at: string;
  updated_at: string;
};

export type Dataset = {
  id: string;
  project_id: string;
  file_name: string;
  file_type: string;
  role: string;
  file_size: number;
  sha256: string;
  metadata_json: Record<string, unknown>;
  created_at: string;
};

export type ResearchTask = {
  id: string;
  project_id: string;
  task_name: string;
  research_question: string;
  input_type: string;
  task_status: string;
  current_stage: string;
  organism: string | null;
  research_plan: Record<string, unknown>;
  qc_report: Record<string, any>;
  review_result: Record<string, any>;
  approval_status: string;
  error_message: string | null;
  created_at: string;
  updated_at: string;
};

export type AgentEvent = {
  id: string;
  task_id: string;
  agent_name: string;
  event_type: string;
  tool_name: string | null;
  input_summary: Record<string, unknown>;
  output_summary: Record<string, unknown>;
  status: string;
  duration_ms: number | null;
  created_at: string;
};

export type ResultRecord = {
  id: string;
  result_type: string;
  metadata: Record<string, unknown>;
  created_at: string;
  download_url: string;
};

export type EvidenceRecord = {
  id: string;
  evidence_type: string;
  source_id: string | null;
  source_url: string | null;
  title: string;
  summary: string;
  metadata: Record<string, any>;
  created_at: string;
};

export type TableResponse = {
  result_type: string;
  total: number;
  offset: number;
  limit: number;
  columns: string[];
  rows: Record<string, unknown>[];
};
