import { AgentEvent } from '../types'

const AGENT_LABELS: Record<string, string> = {
  SupervisorAgent: 'Supervisor 主控',
  ResearchPlannerAgent: 'Research Planner 规划',
  DataQCAgent: 'Data & QC 数据质检',
  WorkflowExecutionAgent: 'Workflow Execution 工作流执行',
  BiologyEvidenceAgent: 'Biology & Evidence 生物学证据',
  ScientificReviewerAgent: 'Scientific Reviewer 科学审核',
  ReportGenerator: 'Report Generator 报告服务',
}

const EV_LABELS: Record<string, string> = {
  agent_start: '开始执行',
  agent_thought: '决策',
  tool_call: '调用工具',
  tool_result: '工具结果 / Observation',
  agent_handoff: '任务交接',
  human_approval: '人工确认',
  agent_completed: '执行完成',
  agent_failed: '执行失败',
}

function summarize(out: Record<string, any>): string {
  if (!out || Object.keys(out).length === 0) return ''
  if (out.error) return `error: ${out.error}`
  try {
    const s = JSON.stringify(out)
    return s.length > 400 ? s.slice(0, 400) + '…' : s
  } catch {
    return String(out)
  }
}

export function AgentTrace({ events }: { events: AgentEvent[] }) {
  if (!events.length) return <div className="empty-hint">暂无 Agent 事件。创建并启动一个研究任务后，这里将实时展示真实的工具调用与观察结果。</div>
  return (
    <div className="trace">
      {events.map((e) => {
        const isError = e.status === 'error' || e.event_type === 'agent_failed'
        return (
          <div key={e.id} className={`trace-item ev-${e.event_type} status-${e.status}`}>
            <div className="trace-head">
              <span className="trace-agent">{AGENT_LABELS[e.agent_name] || e.agent_name}</span>
              <span className="badge gray">{EV_LABELS[e.event_type] || e.event_type}</span>
              {e.tool_name && <span className="badge blue mono">{e.tool_name}</span>}
              {e.status !== 'success' && (
                <span className={`badge ${e.status === 'cancelled' ? 'gray' : isError ? 'red' : 'amber'}`}>{e.status}</span>
              )}
              {e.duration_ms > 0 && <span className="trace-meta">{(e.duration_ms / 1000).toFixed(1)}s</span>}
              <span className="trace-meta">{e.created_at?.slice(11, 19)}</span>
            </div>
            <div className="trace-body">
              {e.event_type === 'tool_result' && (
                <div className="trace-obs"><b>Observation:</b> {summarize(e.output_summary)}</div>
              )}
              {e.event_type === 'agent_handoff' && (e.input_summary as any)?.to && (
                <span className="muted">交接至 {(e.input_summary as any).to} —— {(e.input_summary as any).note || ''}</span>
              )}
              {e.event_type === 'human_approval' && (
                <span className="muted">{JSON.stringify(e.input_summary)}</span>
              )}
              {e.event_type === 'agent_start' && (e.input_summary as any)?.brief && (
                <span className="muted">任务：{(e.input_summary as any).brief}</span>
              )}
              {e.event_type === 'agent_thought' && (e.input_summary as any)?.decision && (
                <span className="muted">
                  {(e.input_summary as any).decision}
                  {(e.input_summary as any)?.rationale ? ` —— ${(e.input_summary as any).rationale}` : ''}
                </span>
              )}
            </div>
          </div>
        )
      })}
    </div>
  )
}
