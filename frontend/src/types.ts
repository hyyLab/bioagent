// Shared API types (mirror backend schemas)
export interface Project {
  id: string
  name: string
  description?: string
  organism?: string
  n_tasks?: number
  n_datasets?: number
  created_at?: string
}

export interface ProjectDetail extends Project {
  datasets: DatasetInfo[]
  tasks: Task[]
}

export interface DatasetInfo {
  id: string
  file_name: string
  file_type: string
  file_size: number
  sha256?: string
  organism?: string
  created_at?: string
}

export interface ResearchPlan {
  research_goal?: string
  organism?: string | null
  experiment_type?: string | null
  comparison?: { control?: string; treatment?: string }
  analysis_tasks?: string[]
  data_input_type?: string | null
  batch_correction?: boolean | null
  missing_information?: string[]
  clarifying_questions?: string[]
  method_rationale?: string[]
  requires_user_confirmation?: boolean
  source_mode?: string
}

export interface Task {
  id: string
  project_id: string
  task_name: string
  research_question: string
  task_status: string
  current_stage: string
  research_plan: ResearchPlan
  analysis_config: Record<string, unknown>
  needs_user_input: { question?: string; blocking?: boolean }
  approval: Record<string, unknown>
  upload_authorization: Record<string, unknown>
  error_message: string
  created_at?: string
  updated_at?: string
}

export interface AgentEvent {
  id: number
  task_id: string
  agent_name: string
  event_type: string
  tool_name: string
  input_summary: Record<string, unknown>
  output_summary: Record<string, unknown>
  status: string
  duration_ms: number
  created_at: string
}

export interface AgentSummary {
  agent_name: string
  n_events: number
  n_tool_calls: number
  tool_names: string[]
  status: string
  first_seen: string
  last_seen: string
}

export interface ResultFile {
  id: string
  result_type: string
  file_path: string
  file_name: string
  metadata: Record<string, unknown>
  url: string
  created_at: string
}

export interface Evidence {
  id: string
  evidence_type: string
  source_id: string
  source_url: string
  title: string
  summary: string
  evidence_metadata: {
    pmid?: string
    doi?: string
    year?: string
    authors?: string
    paper_type?: string
    content_scope?: string
    retrieved_at?: string
  }
  created_at: string
}

export interface ReportInfo {
  report_type: string
  path: string
  url: string
  created_at: string
}

export interface Health {
  status: string
  llm_mode: string
  galaxy_configured: boolean
  galaxy_url: string
  storage_root: string
  app_env: string
}

export interface Dashboard {
  n_projects: number
  n_tasks: number
  tasks_by_status: Record<string, number>
  recent_projects: Project[]
  recent_tasks: Task[]
}

export const STATUS_LABELS: Record<string, string> = {
  queued: '排队中',
  running: '运行中',
  waiting_approval: '等待方案确认',
  waiting_user: '等待用户补充',
  waiting_upload_auth: '等待上传授权',
  waiting_remote: '远程计算中',
  completed: '已完成',
  failed: '失败',
  cancelled: '已取消',
}

export const STATUS_COLORS: Record<string, string> = {
  queued: 'gray',
  running: 'blue',
  waiting_approval: 'amber',
  waiting_user: 'amber',
  waiting_upload_auth: 'amber',
  waiting_remote: 'blue',
  completed: 'green',
  failed: 'red',
  cancelled: 'gray',
}
