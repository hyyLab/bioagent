import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { api, fileText } from '../api'
import { AgentEvent, Evidence, ReportInfo, ResultFile, Task } from '../types'
import { AgentTrace } from '../components/AgentTrace'
import { DataTable, Markdown, useSSE, Column } from '../components/ui'
import { StatusBadge } from '../components/StatusBadge'

export function WorkspacePage() {
  const [sp, setSp] = useSearchParams()
  const taskId = sp.get('task')
  const [task, setTask] = useState<Task | null>(null)
  const [events, setEvents] = useState<AgentEvent[]>([])
  const [agents, setAgents] = useState<any[]>([])
  const [results, setResults] = useState<Record<string, ResultFile[]>>({})
  const [evidence, setEvidence] = useState<Evidence[]>([])
  const [reports, setReports] = useState<ReportInfo[]>([])
  const [input, setInput] = useState('')
  const [chat, setChat] = useState<{ role: 'user' | 'agent' | 'system'; text: string }[]>([])
  const [busy, setBusy] = useState(false)
  const seen = useRef<Set<number>>(new Set())
  const chatEnd = useRef<HTMLDivElement>(null)

  const loadAll = useCallback(async () => {
    if (!taskId) return
    try {
      const t = await api.getTask(taskId)
      setTask(t)
      const evs = await api.events(taskId)
      setEvents(evs)
      setAgents((await api.agents(taskId)).agents)
      setResults(await api.results(taskId))
      setEvidence(await api.evidence(taskId))
      const r = await api.report(taskId).catch(() => [])
      setReports(r)
      return t
    } catch { /* task may not exist yet */ }
  }, [taskId])

  useEffect(() => { loadAll(); const t = setInterval(loadAll, 4000); return () => clearInterval(t) }, [loadAll])

  // SSE live updates
  useSSE(taskId, (ev: AgentEvent) => {
    if (seen.current.has(ev.id)) return
    seen.current.add(ev.id)
    setEvents((prev) => [...prev, ev])
  })

  // derive chat entries from real task state + events
  useEffect(() => {
    if (!task) return
    const entries: { role: 'user' | 'agent' | 'system'; text: string }[] = []
    entries.push({ role: 'user', text: task.research_question })
    const plan = task.research_plan || {}
    if (plan.research_goal) {
      entries.push({
        role: 'agent',
        text: `研究方案已生成（${plan.source_mode === 'llm' ? 'LLM 规划' : '确定性规划'}）：\n• 目标：${plan.research_goal}\n• 物种：${plan.organism || '待补充'}\n• 比较：${plan.comparison?.treatment || '?'} vs ${plan.comparison?.control || '?'}\n• 数据入口：${plan.data_input_type || '未知'}\n请在右侧「方案确认」标签中审核并确认。`,
      })
    }
    if (task.needs_user_input?.question) {
      entries.push({ role: 'system', text: `Agent 需要您补充信息：${task.needs_user_input.question}` })
    }
    if (task.error_message) entries.push({ role: 'system', text: `任务受阻：${task.error_message}` })
    if (task.task_status === 'completed') {
      entries.push({ role: 'agent', text: '分析完成。差异表达结果、通路富集、文献证据与科研报告已就绪，请查看右侧标签页。' })
    }
    setChat(entries)
  }, [task?.task_status, task?.current_stage, task?.needs_user_input?.question, task?.error_message])

  useEffect(() => { chatEnd.current?.scrollIntoView({ behavior: 'smooth' }) }, [chat])

  const send = async () => {
    if (!taskId || !input.trim() || busy) return
    setBusy(true)
    try {
      await api.provideInput(taskId, input.trim())
      setChat((c) => [...c, { role: 'user', text: input.trim() }])
      setInput('')
      await loadAll()
    } catch (e: any) { alert(e.message) }
    setBusy(false)
  }

  const act = async (fn: () => Promise<unknown>) => {
    setBusy(true)
    try { await fn(); await loadAll() } catch (e: any) { alert(e.message) }
    setBusy(false)
  }

  if (!taskId) return <div className="empty-hint">请从项目中选择一个任务打开 Workspace</div>
  if (!task) return <div className="empty-hint">加载任务中...</div>

  const waitingApproval = task.task_status === 'waiting_approval'
  const waitingUpload = task.task_status === 'waiting_upload_auth'

  return (
    <>
      <div className="page-header">
        <div>
          <h1>Research Workspace</h1>
          <div className="sub">
            <Link to={`/projects/${task.project_id}`}>← 项目</Link> · {task.task_name} · <StatusBadge status={task.task_status} pulse />
            <span className="muted" style={{ marginLeft: 8 }}>阶段: {task.current_stage || '-'} · 任务ID: <span className="mono">{task.id}</span></span>
          </div>
        </div>
        <div style={{ display: 'flex', gap: 8 }}>
          {['running', 'queued', 'waiting_user', 'waiting_remote', 'waiting_approval', 'waiting_upload_auth'].includes(task.task_status) && (
            <button className="btn danger" disabled={busy} onClick={() => act(() => api.cancel(taskId!))}>取消任务</button>
          )}
        </div>
      </div>

      <div className="ws">
        {/* ---------- left: research assistant ---------- */}
        <div className="card chat-panel">
          <h3>Research Assistant</h3>
          <div className="chat-log">
            {chat.map((c, i) => (
              <div key={i} className={`msg ${c.role}`} style={{ whiteSpace: 'pre-wrap' }}>{c.text}</div>
            ))}
            {waitingApproval && (
              <div className="msg system">
                <b>方案确认请求</b>：请审核右侧「方案确认」标签中的研究方案与数据质量结论，确认后系统才开始正式分析。
                <div style={{ display: 'flex', gap: 8, marginTop: 8 }}>
                  <button className="btn primary sm" disabled={busy} onClick={() => act(() => api.approve(taskId!, '确认'))}>确认方案，开始分析</button>
                  <button className="btn danger sm" disabled={busy} onClick={() => act(() => api.reject(taskId!, '方案需调整'))}>否决</button>
                </div>
              </div>
            )}
            {waitingUpload && <UploadAuthCard taskId={taskId!} task={task} onDone={() => act(() => Promise.resolve())} />}
            <div ref={chatEnd} />
          </div>
          <div className="chat-input">
            <textarea value={input} onChange={(e) => setInput(e.target.value)}
              placeholder={task.needs_user_input?.question ? '请输入补充信息...' : '追加研究问题或补充信息（用于 Agent 提问的回复）'} />
            <button className="btn primary" disabled={busy || !input.trim()} onClick={send}>发送</button>
          </div>
        </div>

        {/* ---------- right: workspace tabs ---------- */}
        <div>
          <div className="card">
            <Tabs taskId={taskId!} task={task} events={events} agents={agents}
                  results={results} evidence={evidence} reports={reports} reload={loadAll} />
          </div>
        </div>
      </div>
    </>
  )
}

function UploadAuthCard({ taskId, task, onDone }: { taskId: string; task: Task; onDone: () => void }) {
  const manifest: any[] = (task.analysis_config as any)?.dataset_manifest || []
  const cfg = task.analysis_config as any
  return (
    <div className="msg system">
      <b>FASTQ 外部上传授权</b>：分析需要将原始 FASTQ 上传到 Galaxy 服务器执行上游工作流。
      <ul style={{ margin: '8px 0', paddingLeft: 18, fontSize: 12.5 }}>
        <li>目标服务器：<span className="mono">{cfg?.galaxy_url || '（见后端配置 GALAXY_URL）'}</span></li>
        <li>将上传：任务中登记的全部 FASTQ 文件（原始测序数据）</li>
        <li>上传后将在远程执行 FastQC/比对/定量工作流；完成后可随时清理远程数据</li>
        <li>未获您明确授权前，系统不会上传任何数据</li>
      </ul>
      <div style={{ display: 'flex', gap: 8 }}>
        <button className="btn primary sm" onClick={async () => {
          await api.authorizeUpload(taskId, 'authorized', cfg?.galaxy_url || '', manifest.map((d) => d.file_name))
          onDone()
        }}>同意并授权上传</button>
        <button className="btn danger sm" onClick={async () => {
          await api.authorizeUpload(taskId, 'denied', cfg?.galaxy_url || '', [])
          onDone()
        }}>拒绝（不使用远程计算）</button>
      </div>
    </div>
  )
}

const TABS = ['概览', '方案确认', '数据质检', 'Agent Trace', '差异表达', '图表', 'GO/Reactome 富集', '证据中心', '报告'] as const

function Tabs({ taskId, task, events, agents, results, evidence, reports, reload }: {
  taskId: string; task: Task; events: AgentEvent[]; agents: any[]
  results: Record<string, ResultFile[]>; evidence: Evidence[]; reports: ReportInfo[]; reload: () => Promise<Task | undefined>
}) {
  const [tab, setTab] = useState<string>('概览')
  const t = task
  const plan = t.research_plan || {}
  return (
    <div>
      <div className="tabs">
        {TABS.map((x) => (
          <button key={x} className={tab === x ? 'active' : ''} onClick={() => setTab(x)}>{x}</button>
        ))}
      </div>
      {tab === '概览' && (
        <div className="two-col">
          <div>
            <h3 style={{ margin: '4px 0 10px' }}>研究目标</h3>
            <dl className="kv">
              <dt>研究目的</dt><dd>{plan.research_goal || '待生成'}</dd>
              <dt>物种</dt><dd>{plan.organism || '待补充'}</dd>
              <dt>实验类型</dt><dd>{plan.experiment_type || '-'}</dd>
              <dt>比较方向</dt><dd>{plan.comparison?.treatment} vs {plan.comparison?.control}</dd>
              <dt>数据入口</dt><dd>{plan.data_input_type || '未知'}</dd>
              <dt>分析任务</dt><dd>{(plan.analysis_tasks || []).join(' → ') || '-'}</dd>
              <dt>执行模式</dt><dd>{plan.source_mode === 'llm' ? 'LLM ReAct 决策' : plan.source_mode ? '确定性规则决策（未配置 LLM）' : '-'}</dd>
            </dl>
            <h3 style={{ margin: '16px 0 10px' }}>Agent 状态</h3>
            {agents.map((a) => (
              <div key={a.agent_name} style={{ display: 'flex', gap: 8, alignItems: 'center', padding: '5px 0' }}>
                <span style={{ width: 210 }} className="mono">{a.agent_name}</span>
                <span className={`badge ${a.status === 'completed' ? 'green' : a.status === 'running' ? 'blue' : a.status === 'error' ? 'red' : 'gray'}`}>{a.status}</span>
                <span className="muted" style={{ fontSize: 12 }}>工具调用 {a.n_tool_calls} 次{(a.tool_names || []).length ? `：${a.tool_names.join(', ')}` : ''}</span>
              </div>
            ))}
          </div>
          <div>
            <h3 style={{ margin: '4px 0 10px' }}>分析方法依据</h3>
            <ul style={{ margin: 0, paddingLeft: 18, lineHeight: 1.9 }}>
              {(plan.method_rationale || []).map((m, i) => <li key={i}>{m}</li>)}
            </ul>
            {t.error_message && (
              <>
                <h3 style={{ margin: '16px 0 10px', color: 'var(--red)' }}>受阻原因</h3>
                <div style={{ color: 'var(--red)', fontSize: 13 }}>{t.error_message}</div>
              </>
            )}
            <h3 style={{ margin: '16px 0 10px' }}>分析参数</h3>
            <dl className="kv">
              {Object.entries(t.analysis_config || {}).filter(([k]) => k !== 'dataset_ids').map(([k, v]) => (
                <FragmentRow key={k} k={k} v={v} />
              ))}
            </dl>
          </div>
        </div>
      )}

      {tab === '方案确认' && (
        <div className="two-col">
          <div>
            <h3>Research Plan（结构化）</h3>
            <pre className="mono" style={{ background: '#f8fafc', padding: 12, borderRadius: 8, overflow: 'auto', fontSize: 12 }}>
              {JSON.stringify(plan, null, 2)}
            </pre>
          </div>
          <div>
            <h3>确认状态</h3>
            <dl className="kv">
              <dt>当前状态</dt><dd><StatusBadge status={t.task_status} /></dd>
              <dt>审批记录</dt><dd><pre className="mono" style={{ margin: 0 }}>{JSON.stringify(t.approval, null, 2)}</pre></dd>
            </dl>
            {t.task_status === 'waiting_approval' && (
              <div style={{ marginTop: 12 }}>
                <button className="btn primary" onClick={async () => { await api.approve(taskId, '确认'); reload() }}>确认方案，开始分析</button>
                <button className="btn danger" style={{ marginLeft: 8 }} onClick={async () => { await api.reject(taskId, '需调整'); reload() }}>否决</button>
              </div>
            )}
            <p className="muted" style={{ fontSize: 12.5, lineHeight: 1.8 }}>
              确认前系统暂停在 Human Approval 门（LangGraph interrupt），不会执行任何统计计算；
              确认后从 Checkpoint 恢复执行。数据质量存在阻断性问题时系统会转等待用户补充，无法通过确认绕过。
            </p>
          </div>
        </div>
      )}

      {tab === '数据质检' && <QcTab taskId={taskId} results={results} />}

      {tab === 'Agent Trace' && (
        <div>
          <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', marginBottom: 12 }}>
            {agents.map((a) => (
              <span key={a.agent_name} className={`badge ${a.status === 'completed' ? 'green' : a.status === 'error' ? 'red' : 'blue'}`}>
                {a.agent_name} ({a.n_tool_calls})
              </span>
            ))}
          </div>
          <AgentTrace events={events} />
        </div>
      )}

      {tab === '差异表达' && <DeTab taskId={taskId} results={results} />}

      {tab === '图表' && (
        <div className="img-grid">
          {(results['plot'] || []).map((f) => (
            <div key={f.id} className="img-frame">
              <img src={api.fileUrl(f.file_path)} alt={f.file_name} loading="lazy" />
              <div className="muted" style={{ fontSize: 12, marginTop: 6 }}>{f.file_name}
                {'  '}<a href={api.fileUrl(f.file_path)} target="_blank" rel="noreferrer">原图</a>
                {Boolean(f.metadata?.data_file) && (<>{' · '}<a href={api.fileUrl(f.file_path.replace(/[^/]+$/, '') + String(f.metadata.data_file))} target="_blank" rel="noreferrer">数据</a></>)}
              </div>
            </div>
          ))}
          {(results['plot'] || []).length === 0 && <div className="empty-hint">图表将在 PyDESeq2 分析完成后生成</div>}
        </div>
      )}

      {tab === 'GO/Reactome 富集' && <EnrichTab taskId={taskId} results={results} />}

      {tab === '证据中心' && (
        <div>
          <h3>文献证据 <span className="hint">仅基于 PubMed 摘要，未阅读全文；每条含真实 PMID/链接</span></h3>
          {evidence.length === 0 && <div className="empty-hint">暂无文献证据记录</div>}
          {evidence.map((e) => {
            const m = e.evidence_metadata || {}
            let score: any = {}
            try { score = JSON.parse(e.summary || '{}') } catch { /* ignore */ }
            return (
              <div key={e.id} className="card" style={{ marginBottom: 10 }}>
                <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
                  <span className="badge blue">{m.paper_type || 'literature'}</span>
                  <a href={e.source_url} target="_blank" rel="noreferrer" style={{ color: 'var(--accent)', fontWeight: 600 }}>
                    PMID {e.source_id}
                  </a>
                  {m.doi && <span className="muted mono" style={{ fontSize: 12 }}>DOI: {m.doi}</span>}
                  <span className="muted">{m.year}</span>
                  <span className="badge gray">{m.content_scope || 'abstract only'}</span>
                  <span className="muted" style={{ fontSize: 12 }}>检索于 {(m.retrieved_at || '').slice(0, 19).replace('T', ' ')}</span>
                </div>
                <div style={{ margin: '8px 0 4px', fontWeight: 600 }}>{e.title}</div>
                {m.authors && <div className="muted" style={{ fontSize: 12 }}>{m.authors}</div>}
                {(score.genes_mentioned || []).length > 0 && (
                  <div style={{ marginTop: 6 }}>
                    <span className="muted" style={{ fontSize: 12 }}>摘要中提及的候选基因：</span>
                    {(score.genes_mentioned || []).map((g: string) => <span key={g} className="file-chip">{g}</span>)}
                  </div>
                )}
                {(score.pathways_mentioned || []).length > 0 && (
                  <div style={{ marginTop: 4 }}>
                    <span className="muted" style={{ fontSize: 12 }}>涉及通路：</span>
                    {(score.pathways_mentioned || []).map((g: string) => <span key={g} className="file-chip">{g}</span>)}
                  </div>
                )}
                <div className="muted" style={{ fontSize: 12, marginTop: 6 }}>
                  注意：文献提及某基因不等于支持本研究结论；文献的物种、癌种与实验条件可能与当前研究不同。
                </div>
              </div>
            )
          })}
        </div>
      )}

      {tab === '报告' && <ReportTab taskId={taskId} reports={reports} />}
    </div>
  )
}

function FragmentRow({ k, v }: { k: string; v: unknown }) {
  return (<><dt>{k}</dt><dd className="mono">{typeof v === 'object' ? JSON.stringify(v) : String(v ?? '')}</dd></>)
}

function QcTab({ taskId, results }: { taskId: string; results: Record<string, ResultFile[]> }) {
  const [report, setReport] = useState<any>(null)
  useEffect(() => {
    const qcFiles = (results['differential_expression'] || []).length // noop
    void qcFiles
    // fetch the qc report via the first plot-less route: use file endpoint by convention
    // qc dir is derived from any result file path; we instead load via results meta
  }, [results, taskId])
  const matrixPlots = (results['plot'] || []).filter((f) => /pca|correlation|distance|library|distribution/.test(f.file_name))
  return (
    <div>
      <h3>QC 图表（来自真实分析数据）</h3>
      <div className="img-grid">
        {matrixPlots.map((f) => (
          <div key={f.id} className="img-frame">
            <img src={api.fileUrl(f.file_path)} alt={f.file_name} loading="lazy" />
            <div className="muted" style={{ fontSize: 12, marginTop: 6 }}>{f.file_name}</div>
          </div>
        ))}
        {matrixPlots.length === 0 && <div className="empty-hint">QC 图表生成后在此展示</div>}
      </div>
      <h3 style={{ marginTop: 18 }}>QC 报告文件</h3>
      <p className="muted" style={{ fontSize: 12.5 }}>
        qc/count_matrix_report.json、qc/experimental_design_report.json、qc/data_quality_report.json
        存储于任务目录（可通过结果文件接口访问）。阻断性错误会在 Agent Trace 与对话区明示。
      </p>
    </div>
  )
}

function DeTab({ taskId, results }: { taskId: string; results: Record<string, ResultFile[]> }) {
  const [csv, setCsv] = useState<{ name: string; rows: string[][] } | null>(null)
  const deFiles = results['differential_expression'] || []
  const sigFile = deFiles.find((f) => f.file_name === 'significant_genes.csv')
  const resultsFile = deFiles.find((f) => f.file_name === 'deseq2_results.csv')

  const loadCsv = async (f: ResultFile) => {
    const text = await fileText(api.fileUrl(f.file_path))
    const rows = text.trim().split('\n').map((l) => l.split(','))
    setCsv({ name: f.file_name, rows })
  }
  useEffect(() => { if (sigFile) loadCsv(sigFile) }, [sigFile?.id])

  if (!deFiles.length) return <div className="empty-hint">差异表达分析完成后在此展示结果</div>
  const header = csv?.rows[0] || []
  const body = csv?.rows.slice(1) || []
  const columns: Column<Record<string, any>>[] = header.map((h, i) => ({
    key: String(i), label: h, mono: i > 0,
    render: (r) => (i === 0 ? <b>{r[i]}</b> : formatNum(r[i])),
  }))
  return (
    <div>
      <div className="table-toolbar" style={{ marginBottom: 4 }}>
        <select value={csv?.name || ''} onChange={(e) => {
          const f = deFiles.find((x) => x.file_name === e.target.value)
          if (f) loadCsv(f)
        }}>
          {deFiles.filter((f) => f.file_name.endsWith('.csv')).map((f) => (
            <option key={f.id} value={f.file_name}>{f.file_name}</option>
          ))}
        </select>
        <span className="muted" style={{ fontSize: 12.5 }}>PyDESeq2 Wald test + BH 校正的真实输出</span>
      </div>
      {csv && <DataTable columns={columns} rows={body.map((r) => Object.fromEntries(r.map((v, i) => [String(i), v])))}
        csvName={csv.name.replace('.csv', '')} pageSize={15} />}
      {resultsFile && <p className="muted" style={{ fontSize: 12.5 }}>
        完整结果共 {resultsFile.file_name}（<a href={api.fileUrl(resultsFile.file_path)} target="_blank" rel="noreferrer">下载全部</a>）</p>}
    </div>
  )
}

function EnrichTab({ taskId, results }: { taskId: string; results: Record<string, ResultFile[]> }) {
  const [sel, setSel] = useState<string>('')
  const [csv, setCsv] = useState<{ name: string; rows: string[][] } | null>(null)
  const files = (results['enrichment'] || []).filter((f) => f.file_name.endsWith('.csv'))
  useEffect(() => { if (files.length && !sel) setSel(files[0].file_name) }, [files.length])
  useEffect(() => {
    const f = files.find((x) => x.file_name === sel)
    if (f) fileText(api.fileUrl(f.file_path)).then((text) => {
      setCsv({ name: f.file_name, rows: text.trim().split('\n').map((l) => l.split(',')) })
    })
  }, [sel])
  if (!files.length) return <div className="empty-hint">富集分析完成后在此展示（g:Profiler GO + Reactome）</div>
  const header = csv?.rows[0] || []
  const body = csv?.rows.slice(1) || []
  const columns: Column<Record<string, any>>[] = header.map((h, i) => ({
    key: String(i), label: h, mono: i !== 1,
    render: (r) => (i === 1 ? r[i] : formatNum(r[i])),
  }))
  return (
    <div>
      <div className="table-toolbar">
        <select value={sel} onChange={(e) => setSel(e.target.value)}>
          {files.map((f) => <option key={f.id} value={f.file_name}>{f.file_name}</option>)}
        </select>
        <span className="muted" style={{ fontSize: 12.5 }}>API 原始返回（含原始 p 值与校正 p 值）</span>
      </div>
      {csv && <DataTable columns={columns} rows={body.map((r) => Object.fromEntries(r.map((v, i) => [String(i), v])))}
        csvName={csv.name.replace('.csv', '')} pageSize={15} />}
    </div>
  )
}

function ReportTab({ taskId, reports }: { taskId: string; reports: ReportInfo[] }) {
  const [md, setMd] = useState('')
  const mdReport = reports.find((r) => r.report_type === 'markdown')
  useEffect(() => {
    if (mdReport) fileText(api.fileUrl(mdReport.path)).then(setMd)
  }, [mdReport?.url])
  if (!reports.length) return <div className="empty-hint">报告将在审核通过后生成（Markdown / HTML / PDF）</div>
  return (
    <div>
      <div className="table-toolbar">
        {reports.map((r) => (
          <a key={r.report_type} className="file-chip" href={api.fileUrl(r.path)} target="_blank" rel="noreferrer">
            下载 {r.report_type.toUpperCase()}
          </a>
        ))}
      </div>
      {md && <Markdown text={md} />}
    </div>
  )
}

function formatNum(v: string): string {
  if (v === undefined || v === '') return ''
  const n = Number(v)
  if (isNaN(n)) return v
  if (n !== 0 && Math.abs(n) < 0.001) return n.toExponential(2)
  if (Math.abs(n) >= 10000) return n.toFixed(0)
  return String(Math.round(n * 10000) / 10000)
}
