import { useEffect, useRef, useState } from 'react'
import { del, downloadCsv, fileUrl, get, post, upload } from './api'

type Page = 'dashboard' | 'projects' | 'workspace' | 'trace' | 'results' | 'evidence' | 'reports'
type Rec = Record<string, any>

const PAGES: { id: Page; label: string; hint: string }[] = [
  { id: 'dashboard', label: '总览', hint: '工作台概况' },
  { id: 'projects', label: '项目管理', hint: '项目与数据' },
  { id: 'workspace', label: '研究工作台', hint: '任务提交与方案确认' },
  { id: 'trace', label: 'Agent 执行追踪', hint: '工具调用与任务交接' },
  { id: 'results', label: '分析结果', hint: '统计与图表' },
  { id: 'evidence', label: '文献证据', hint: 'PubMed 证据中心' },
  { id: 'reports', label: '科研报告', hint: '报告与执行日志' },
]

const PLOT_LABELS: Record<string, string> = {
  library_size_plot: '文库大小', expression_distribution_plot: '表达分布',
  pca_plot: 'PCA 主成分分析', volcano_plot: '火山图',
  sample_correlation_heatmap: '样本相关性热图', sample_distance_heatmap: '样本距离热图',
  differential_gene_heatmap: '差异基因热图',
}
const plotLabel = (n: string) => PLOT_LABELS[n] || n

const REPORT_LABELS: Record<string, string> = {
  markdown: 'Markdown 报告', html: 'HTML 报告', pdf: 'PDF 报告',
}

const TASK_LABELS: Record<string, string> = {
  quality_control: '数据质控', differential_expression: '差异表达分析',
  pathway_enrichment: '通路富集分析', literature_research: '文献证据检索',
}
const taskLabel = (k: string) => TASK_LABELS[k] || k

function usePolled<T>(key: string, loader: () => Promise<T>, ms = 2500, enabled = true) {
  const [data, setData] = useState<T | null>(null)
  const [error, setError] = useState('')
  const [tick, setTick] = useState(0)
  useEffect(() => {
    if (!enabled) {
      setData(null)
      setError('')
      return
    }
    let alive = true
    const run = () => loader()
      .then(d => { if (alive) { setData(d); setError('') } })
      .catch(e => { if (alive) setError(String(e?.message || e)) })
    run()
    const id = ms > 0 ? setInterval(run, ms) : undefined
    return () => { alive = false; if (id) clearInterval(id) }
  }, [key, ms, tick, enabled])
  return { data, error, refresh: () => setTick(t => t + 1) }
}

/** Custom dropdown: native <select> popups do not open in the embedded preview browser. */
function Picker({ label, value, items, placeholder, onSelect }: {
  label: string
  value: string
  items: { id: string; text: string; hint?: string }[]
  placeholder: string
  onSelect: (id: string) => void
}) {
  const [open, setOpen] = useState(false)
  const ref = useRef<HTMLDivElement>(null)
  useEffect(() => {
    if (!open) return
    const close = (e: MouseEvent) => {
      if (ref.current && !ref.current.contains(e.target as Node)) setOpen(false)
    }
    document.addEventListener('mousedown', close)
    return () => document.removeEventListener('mousedown', close)
  }, [open])
  const selected = items.find(i => i.id === value)
  return <div className="picker" ref={ref}>
    <button type="button" className={`picker-btn ${open ? 'open' : ''}`}
      onClick={() => setOpen(o => !o)} aria-expanded={open}>
      <span className="picker-label">{label}</span>
      <span className={`picker-value ${selected ? '' : 'empty'}`}>
        {selected?.text || placeholder}
      </span>
      <span className="picker-arrow">▾</span>
    </button>
    {open && <div className="picker-menu">
      {items.length === 0 && <div className="picker-empty">暂无可选项，请先在「项目管理」创建</div>}
      {items.map(i => <button type="button" key={i.id}
        className={`picker-item ${i.id === value ? 'selected' : ''}`}
        onClick={() => { onSelect(i.id); setOpen(false) }}>
        <span className="picker-item-text">{i.text}</span>
        {i.hint && <span className="picker-item-hint">{i.hint}</span>}
      </button>)}
    </div>}
  </div>
}

function statusTag(s: string) {
  const v = (s || '').toLowerCase()
  const cls = /fail|error|block|cancel|reject|needs_attention/.test(v) ? 'danger'
    : /success|complete|pass|approved|ok/.test(v) ? 'ok'
      : /wait|pending|running|queued|required|warning/.test(v) ? 'warn' : 'grey'
  return <span className={`tag ${cls}`}>{s || '未知'}</span>
}

function KV({ items }: { items: [string, any][] }) {
  return <dl className="kv">{items.map(([k, v]) => (
    <div key={k} style={{ display: 'contents' }}>
      <dt>{k}</dt><dd>{v === null || v === undefined || v === '' ? '—' :
        typeof v === 'object' ? <span className="mono">{JSON.stringify(v)}</span> : String(v)}</dd>
    </div>
  ))}</dl>
}

function ErrorBox({ text }: { text: string }) {
  return text ? <div className="notice danger">{text}</div> : null
}

// ---------------------------------------------------------------------------
function Dashboard({ config, onOpen }: { config: Rec | null; onOpen: (p: Page, id?: string) => void }) {
  const { data, error } = usePolled<Rec>('dashboard', () => get('/dashboard'), 4000)
  const llm = config?.llm_configured
  const galaxy = config?.galaxy_configured
  return <>
    <ErrorBox text={error} />
    <div className="grid cols-4">
      {[
        ['科研项目', data?.n_projects ?? 0, '项目总数'],
        ['研究任务', data?.n_tasks ?? 0, '任务总数'],
        ['运行中', data?.n_running ?? 0, '进行中任务'],
        ['已完成', data?.n_completed ?? 0, '已完成任务'],
      ].map(([label, value, sub]) => (
        <div className="card" key={String(label)}>
          <div className="stat">{value}</div>
          <div className="stat-label">{label} · {sub}</div>
        </div>
      ))}
    </div>
    <div className="grid cols-2" style={{ marginTop: 16 }}>
      <div className="card">
        <h2>最近研究任务</h2>
        <ul className="list">
          {(data?.recent_tasks || []).map((t: Rec) => (
            <li key={t.id} style={{ display: 'flex', justifyContent: 'space-between', gap: 10 }}>
              <span><button className="btn ghost small" onClick={() => onOpen('workspace', t.id)}>{t.task_name}</button>
                <div className="muted" style={{ marginTop: 4 }}>{(t.research_question || '').slice(0, 90)}</div></span>
              <span>{statusTag(t.task_status)}</span>
            </li>
          ))}
          {!data?.recent_tasks?.length && <li className="muted">暂无任务，请先在「研究工作台」提交研究问题。</li>}
        </ul>
      </div>
      <div className="card">
        <h2>Agent 与服务状态</h2>
        <ul className="list">
          {Object.entries(data?.agent_status || {}).map(([name, s]: [string, any]) => (
            <li key={name} style={{ display: 'flex', justifyContent: 'space-between' }}>
              <span>{name}</span><span>{statusTag(s.last_status)}{' '}
                <span className="muted">{s.last_event}</span></span>
            </li>
          ))}
        </ul>
        <h3>运行时配置</h3>
        <KV items={[
          ['大语言模型', llm ? `${config?.llm_model} · 已配置` : '未配置 · 使用确定性 ReAct 策略'],
          ['Galaxy 服务', galaxy ? config?.galaxy_url : '未配置（CONFIG_REQUIRED）· FASTQ 上游未验证'],
          ['NCBI 邮箱', config?.ncbi_email_configured ? '已配置' : '未设置（PubMed 可匿名但建议配置）'],
          ['工具数量', config?.tool_count ?? '—'],
          ['存储目录', config?.storage_root ?? '—'],
        ]} />
        <div className="notice info">
          {llm
            ? `当前由 ${config?.llm_model} 决定工具选择与终止时机；事实参数由真实 State / Observation 注入，统计结果与文献证据仍来自真实工具。未配置密钥时自动回退确定性 ReAct 策略。`
            : '未配置大语言模型时，系统仍执行真实工具调用并把 Observation 反馈给下一轮决策，但决策由确定性策略产生，事件与配置中明确标记，不冒充模型驱动。'}
        </div>
      </div>
    </div>
  </>
}

// ---------------------------------------------------------------------------
function Projects({ projectId, setProjectId, refreshProjects }: {
  projectId: string; setProjectId: (v: string) => void; refreshProjects: () => void
}) {
  const { data: projects, error, refresh } = usePolled<Rec[]>('projects', () => get('/projects'), 6000)
  const { data: detail } = usePolled<Rec>(`project:${projectId}`,
    () => projectId ? get(`/projects/${projectId}`) : Promise.resolve({} as Rec), 6000)
  const [name, setName] = useState('')
  const [organism, setOrganism] = useState('Homo sapiens')
  const [file, setFile] = useState<File | null>(null)
  const [kind, setKind] = useState('COUNT_MATRIX')
  const [msg, setMsg] = useState('')
  const [err, setErr] = useState('')

  const create = async () => {
    try {
      const r = await post<Rec>('/projects', { name, description: '', organism })
      setProjectId(r.id); setName(''); refresh(); refreshProjects(); setMsg(`项目已创建：${r.id}`)
    } catch (e: any) { setErr(e.message) }
  }
  const doUpload = async () => {
    if (!file || !projectId) { setErr('请先选择项目与文件'); return }
    try {
      const r = await upload(`/projects/${projectId}/datasets`, file, kind)
      setMsg(`已上传 ${r.file_name}（${(r.file_size / 1024).toFixed(1)} KB，SHA-256 ${r.sha256.slice(0, 12)}…）`)
      setFile(null); refresh()
    } catch (e: any) { setErr(e.message) }
  }
  return <>
    <ErrorBox text={error || err} />
    {msg && <div className="notice ok">{msg}</div>}
    <div className="grid cols-2">
      <div className="card">
        <h2>创建项目</h2>
        <label>项目名称</label>
        <input type="text" value={name} onChange={e => setName(e.target.value)} placeholder="例如：药物处理 RNA-seq 实验" />
        <label>物种</label>
        <select value={organism} onChange={e => setOrganism(e.target.value)}>
          <option>Homo sapiens</option><option>Mus musculus</option><option>Rattus norvegicus</option>
          <option value="">未指定</option>
        </select>
        <div className="btn-row"><button className="btn" onClick={create} disabled={!name}>创建项目</button></div>
        <h3>全部项目</h3>
        <ul className="list">
          {(projects || []).map(p => (
            <li key={p.id} style={{ display: 'flex', justifyContent: 'space-between', gap: 8 }}>
              <span><b>{p.name}</b><div className="muted">{p.organism || '未指定物种'} · {p.n_datasets} 文件 · {p.n_tasks} 任务</div></span>
              <span className="btn-row" style={{ margin: 0 }}>
                <button className="btn ghost small" onClick={() => { setProjectId(p.id); refreshProjects() }}>选择</button>
                <button className="btn ghost small" onClick={async () => {
                  if (confirm(`删除项目 ${p.name} 及其数据？`)) { await del(`/projects/${p.id}`); refresh(); refreshProjects() }
                }}>删除</button>
              </span>
            </li>
          ))}
          {!projects?.length && <li className="muted">暂无项目</li>}
        </ul>
      </div>
      <div className="card">
        <h2>上传数据 · {detail?.name || '未选择项目'}</h2>
        <div className="card-sub">支持基因水平原始计数矩阵、样本信息表、样本清单、FASTQ(.gz)。文件按项目隔离并计算 SHA-256。</div>
        <label>选择文件</label>
        <input type="text" value={file?.name || ''} readOnly placeholder="使用下方文件选择器" />
        <input type="file" style={{ marginTop: 8, border: 'none', padding: 0 }}
          onChange={e => setFile(e.target.files?.[0] || null)} />
        <label>数据类型</label>
        <select value={kind} onChange={e => setKind(e.target.value)}>
          <option value="COUNT_MATRIX">COUNT_MATRIX · 基因水平原始计数</option>
          <option value="METADATA">METADATA · 样本 / 分组 / 批次</option>
          <option value="SAMPLESHEET">SAMPLESHEET · FASTQ 样本清单</option>
          <option value="FASTQ">FASTQ · 原始测序数据</option>
          <option value="OTHER">OTHER · 其它</option>
        </select>
        <div className="btn-row"><button className="btn" onClick={doUpload} disabled={!file || !projectId}>上传</button></div>
        <h3>数据集</h3>
        <ul className="list">
          {(detail?.datasets || []).map((d: Rec) => (
            <li key={d.id} style={{ display: 'flex', justifyContent: 'space-between', gap: 8 }}>
              <span><b>{d.file_name}</b><div className="muted mono">{d.sha256?.slice(0, 20)}… · {(d.file_size / 1024).toFixed(1)} KB</div></span>
              <span className="tag">{d.kind}</span>
            </li>
          ))}
          {!detail?.datasets?.length && <li className="muted">该项目还没有上传文件</li>}
        </ul>
      </div>
    </div>
  </>
}

// ---------------------------------------------------------------------------
function Workspace({ projectId, taskId, setTaskId, setPage }: {
  projectId: string; taskId: string; setTaskId: (v: string) => void; setPage: (p: Page) => void
}) {
  const { data: task, error } = usePolled<Rec>(`task:${taskId}`,
    () => taskId ? get(`/tasks/${taskId}`) : Promise.resolve(null as any), 2200)
  const { data: project } = usePolled<Rec>(`ws-project:${projectId}`,
    () => projectId ? get(`/projects/${projectId}`) : Promise.resolve({} as Rec), 8000)
  const { data: cfg } = usePolled<Rec>('config', () => get('/config'), 30000)
  const [question, setQuestion] = useState('我想研究某种药物对人类细胞基因表达的影响。我已经准备好了 RNA-seq 数据，请比较处理组和对照组的差异表达基因，分析受到影响的主要生物学通路，并检索相关文献，帮助我判断这些结果是否有生物学意义。')
  const [padj, setPadj] = useState('0.05')
  const [lfc, setLfc] = useState('1.0')
  const [dtype, setDtype] = useState('raw_counts')
  const [confirmedCounts, setConfirmedCounts] = useState(true)
  const [answers, setAnswers] = useState('')
  const [note, setNote] = useState('')
  const [busy, setBusy] = useState(false)
  const [localErr, setLocalErr] = useState('')

  const act = async (fn: () => Promise<any>) => {
    setBusy(true); setLocalErr('')
    try { await fn() } catch (e: any) { setLocalErr(e.message) } finally { setBusy(false) }
  }
  const submit = () => act(async () => {
    const r = await post<Rec>('/tasks', {
      project_id: projectId, research_question: question,
      task_name: '药物处理差异表达分析',
      analysis_config: {
        padj_threshold: Number(padj), log2fc_threshold: Number(lfc),
        declared_data_type: dtype, user_confirmed_raw_counts: confirmedCounts,
      },
    })
    setTaskId(r.id)
  })
  const cp = task?.checkpoint || {}
  const plan = task?.research_plan || cp.research_plan || {}
  const review = cp.review_result || {}

  return <>
    <ErrorBox text={error || localErr} />
    <div className="grid workspace">
      <div className="card">
        <h2>研究助手</h2>
        <div className="card-sub">用自然语言描述研究目的；Supervisor（主控）会调度 5 个专业 Agent 执行真实工具。</div>
        <label>研究任务</label>
        <textarea value={question} onChange={e => setQuestion(e.target.value)} />
        <div className="field-row">
          <div><label>padj 阈值</label><input type="number" step="0.01" value={padj} onChange={e => setPadj(e.target.value)} /></div>
          <div><label>|log2FC| 阈值</label><input type="number" step="0.1" value={lfc} onChange={e => setLfc(e.target.value)} /></div>
        </div>
        <label>声明的数据类型</label>
        <select value={dtype} onChange={e => setDtype(e.target.value)}>
          <option value="raw_counts">raw_counts · 基因水平原始计数</option>
          <option value="TPM">TPM · 归一化表达量（将被阻止）</option>
          <option value="FPKM">FPKM · 归一化表达量（将被阻止）</option>
          <option value="salmon_quant">Salmon quant.sf · 转录本定量（将被阻止）</option>
          <option value="">未声明</option>
        </select>
        <div className="checkbox-row"><input type="checkbox" checked={confirmedCounts}
          onChange={e => setConfirmedCounts(e.target.checked)} id="confirm-counts" />
          <label htmlFor="confirm-counts" style={{ margin: 0 }}>我确认上传的是基因水平原始计数矩阵（仅整数形式不足以证明，需明确确认）</label></div>
        <div className="btn-row"><button className="btn" onClick={submit} disabled={!projectId || busy}>提交研究任务</button>
          <button className="btn ghost" onClick={() => setPage('trace')} disabled={!taskId}>查看 Agent 执行追踪</button></div>

        <h3>对话与人工确认</h3>
        <div className="chat">
          <div className="bubble user"><div className="who">用户</div>{question}</div>
          <div className="bubble agent"><div className="who">Supervisor · 主控 Agent</div>
            任务状态：{statusTag(task?.task_status || '未开始')} · 阶段 {task?.current_stage || '—'}<br />
            {cp.current_agent && <>当前 Agent：<b>{cp.current_agent}</b><br /></>}
            {cp.pipeline_status && <>工作流状态：<b>{cp.pipeline_status}</b></>}
          </div>
          {(cp.execution_errors || []).length > 0 && <div className="bubble agent">
            <div className="who">Supervisor · 执行问题</div>
            {(cp.execution_errors || []).map((e: string, i: number) => <div key={i} className="error">• {e}</div>)}
          </div>}
          {(cp.clarification_questions || []).length > 0 && <div className="bubble agent">
            <div className="who">Supervisor · 需要补充信息</div>
            {(cp.clarification_questions || []).map((q: string, i: number) => <div key={i}>• {q}</div>)}
          </div>}
          {plan.research_goal && <div className="bubble agent">
            <div className="who">Research Planner（研究规划）· 研究方案</div>
            <b>{plan.research_goal}</b><br />
            物种：{plan.organism || '未提供'} · 数据入口：{plan.data_input_type}<br />
            比较：{plan.comparison?.control || '?'} → {plan.comparison?.treatment || '?'}<br />
            分析任务：{(plan.analysis_tasks || []).map(taskLabel).join('、')}
          </div>}
          {review.verdict && <div className="bubble agent">
            <div className="who">Scientific Reviewer（科学审核）· 审核结论</div>
            {statusTag(review.verdict)} · {(review.issues || []).length} 条问题<br />
            {(review.limitations || []).slice(0, 3).map((l: string, i: number) => <div key={i}>• {l}</div>)}
          </div>}
        </div>

        {task?.task_status === 'awaiting_plan_approval' && <div className="notice">
          <b>研究方案确认</b>：正式分析开始前请审核研究目的、物种、分组、比较方向与分析参数。
          <div className="btn-row">
            <button className="btn" disabled={busy} onClick={() => act(() => post(`/tasks/${taskId}/approve`, {
              note, overrides: { padj_threshold: Number(padj), log2fc_threshold: Number(lfc) }
            }))}>确认并开始分析</button>
            <button className="btn ghost danger" disabled={busy}
              onClick={() => act(() => post(`/tasks/${taskId}/reject`, { note }))}>拒绝</button>
          </div>
          <input type="text" style={{ marginTop: 8 }} value={note} onChange={e => setNote(e.target.value)} placeholder="审批备注（可选）" />
        </div>}
        {task?.task_status === 'awaiting_user_input' && <div className="notice">
          <b>需要补充信息</b>：请回答上方 Agent 的问题。
          <textarea style={{ marginTop: 8 }} value={answers} onChange={e => setAnswers(e.target.value)}
            placeholder='例如 {"declared_data_type":"raw_counts","user_confirmed_raw_counts":true}' />
          <div className="btn-row"><button className="btn" disabled={busy} onClick={() => act(async () => {
            let parsed: Rec = {}
            try { parsed = answers.trim() ? JSON.parse(answers) : {} } catch { throw new Error('请输入合法 JSON') }
            await post(`/tasks/${taskId}/provide-input`, { answers: parsed })
          })}>提交补充信息</button></div>
        </div>}
        {task?.task_status === 'awaiting_upload_authorization' && <div className="notice danger">
          <b>FASTQ 外部上传授权</b>：原始测序数据将发送到 <span className="mono">{cfg?.galaxy_url || '（未配置 Galaxy URL）'}</span>。
          未获明确授权前系统不会上传任何 FASTQ。
          <div className="btn-row">
            <button className="btn" disabled={busy} onClick={() => act(() => post(`/tasks/${taskId}/authorize-upload`, { confirm: true, note }))}>我明确授权上传</button>
            <button className="btn ghost" disabled={busy} onClick={() => act(() => post(`/tasks/${taskId}/authorize-upload`, { confirm: false, note: '拒绝上传' }))}>拒绝上传并停止</button>
          </div>
        </div>}
        {task && !['queued', 'running'].includes(task.task_status) && <div className="notice info">
          <b>结果审核</b>：可查看分析结果、文献证据与科学审核意见，或追加研究问题继续检索。
          <div className="btn-row">
            <button className="btn ghost small" onClick={() => setPage('results')}>查看结果</button>
            <button className="btn ghost small" onClick={() => setPage('evidence')}>查看证据</button>
            <button className="btn ghost small" onClick={() => setPage('reports')}>查看报告</button>
            <button className="btn ghost small" onClick={() => act(() => post<Rec>('/tasks', {
              project_id: projectId, research_question: `${question}\n\n追加问题：请进一步检索与关键差异基因相关的文献证据。`,
              task_name: '追加文献检索', analysis_config: task.analysis_config || {},
            }).then(r => setTaskId(r.id)))}>追加研究问题</button>
          </div>
        </div>}
        <div className="btn-row">
          <button className="btn ghost small" disabled={!taskId || busy}
            onClick={() => act(() => post(`/tasks/${taskId}/cancel`, {}))}>取消任务</button>
        </div>
      </div>

      <div className="card">
        <h2>项目与实验信息</h2>
        <KV items={[
          ['项目', project?.name || '未选择'],
          ['物种', project?.organism || '—'],
          ['任务 ID', taskId || '—'],
          ['任务状态', task?.task_status || '—'],
          ['当前阶段', task?.current_stage || '—'],
          ['下一检查点', (cp.next_nodes || []).join(', ') || '—'],
          ['审批状态', cp.approval_status || '—'],
          ['事件数', cp.n_agent_events ?? 0],
          ['观察数', cp.n_tool_observations ?? 0],
        ]} />
        <h3>数据集</h3>
        <ul className="list">
          {(project?.datasets || []).map((d: Rec) => <li key={d.id}>
            {d.file_name} <span className="tag">{d.kind}</span>
            <div className="muted mono">{d.sha256?.slice(0, 24)}…</div></li>)}
          {!project?.datasets?.length && <li className="muted">请先上传数据</li>}
        </ul>
        <h3>研究方案</h3>
        {plan.research_goal ? <KV items={[
          ['研究目标', plan.research_goal], ['物种', plan.organism],
          ['实验类型', plan.experiment_type], ['数据入口', plan.data_input_type],
          ['对照组', plan.comparison?.control], ['处理组', plan.comparison?.treatment],
          ['批次校正', String(plan.batch_correction)], ['方案已确认', String(plan.confirmed)],
        ]} /> : <div className="muted">尚未生成研究方案</div>}
        <h3>分析与工作流</h3>
        <KV items={[
          ['工作流状态', cp.pipeline_status || '—'],
          ['分析引擎', cp.analysis_results?.engine || '—'],
          ['引擎版本', cp.analysis_results?.engine_version || '—'],
          ['检验基因数', cp.analysis_results?.summary?.n_genes_tested ?? '—'],
          ['显著基因数', cp.analysis_results?.summary?.n_significant ?? '—'],
          ['报告路径', cp.report_path || '—'],
        ]} />
        <h3>方法选择理由</h3>
        <ul className="list">
          {Object.entries(plan.method_rationale || {}).map(([k, v]: [string, any]) =>
            <li key={k}><b>{taskLabel(k)}</b><div className="muted">{v}</div></li>)}
          {!Object.keys(plan.method_rationale || {}).length && <li className="muted">—</li>}
        </ul>
      </div>
    </div>
  </>
}

// ---------------------------------------------------------------------------
function Trace({ taskId }: { taskId: string }) {
  const { data: events, error } = usePolled<Rec[]>(`events:${taskId}`,
    () => taskId ? get(`/tasks/${taskId}/events?limit=1000`) : Promise.resolve([] as Rec[]), 1800)
  const { data: agents } = usePolled<Rec>(`agents:${taskId}`,
    () => taskId ? get(`/tasks/${taskId}/agents`) : Promise.resolve({} as Rec), 5000)
  const [filter, setFilter] = useState('all')
  const shown = (events || []).filter(e => filter === 'all' || e.agent_name === filter)
  return <>
    <ErrorBox text={error} />
    <div className="grid cols-2">
      <div className="card">
        <h2>Agent 清单与工具白名单</h2>
        <div className="card-sub">工具白名单来自后端注册表，大语言模型无法调用白名单外的工具。</div>
        <ul className="list">
          {(agents?.agents || []).map((a: Rec) => <li key={a.name}>
            <b>{a.name}</b> {agents?.current_agent === a.name && <span className="tag ok">当前执行</span>}
            <div className="muted" style={{ marginTop: 4, lineHeight: 1.6 }}>{(a.tools || []).join(' · ') || '—'}</div>
          </li>)}
        </ul>
      </div>
      <div className="card">
        <h2>执行统计</h2>
        <KV items={[
          ['当前 Agent', agents?.current_agent || '—'],
          ['当前阶段', agents?.current_stage || '—'],
          ['事件总数', (events || []).length],
          ['工具调用', (events || []).filter(e => e.event_type === 'tool_call').length],
          ['观察结果', (events || []).filter(e => e.event_type === 'observation').length],
          ['任务交接', (events || []).filter(e => e.event_type === 'agent_handoff').length],
          ['人工确认', (events || []).filter(e => e.event_type === 'human_approval').length],
          ['失败次数', (events || []).filter(e => e.status === 'failed').length],
        ]} />
        <div className="notice info">时间轴完全来自真实 Agent Event 记录；不展示模型内部思维链。</div>
      </div>
    </div>
    <div className="card" style={{ marginTop: 16 }}>
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: 12, flexWrap: 'wrap' }}>
        <h2 style={{ margin: 0 }}>Agent 执行追踪</h2>
        <select style={{ maxWidth: 260 }} value={filter} onChange={e => setFilter(e.target.value)}>
          <option value="all">全部 Agent</option>
          {PAGES && (agents?.agents || []).map((a: Rec) => <option key={a.name} value={a.name}>{a.name}</option>)}
        </select>
      </div>
      <div className="trace" style={{ marginTop: 16 }}>
        {shown.map(e => {
          const cls = e.status === 'failed' ? 'failed' : e.event_type === 'human_approval' ? 'approval' : ''
          return <div className={`trace-item ${cls}`} key={e.id}>
            <div className="trace-head">
              <b>{e.agent_name}</b>
              <span className="tag grey">{e.event_type}</span>
              {e.tool_name && <span className="tag">{e.tool_name}</span>}
              {statusTag(e.status)}
              <span className="muted mono">{e.duration_ms} ms · {e.timestamp}</span>
            </div>
            <div className="trace-body">
              {e.event_type === 'observation' && <><b>观察结果：</b> {JSON.stringify(e.output_summary?.observation || e.output_summary).slice(0, 400)}</>}
              {e.event_type === 'decision' && <><b>决策依据：</b> {e.output_summary?.rationale || e.output_summary?.action || '—'}</>}
              {e.event_type === 'tool_call' && <><b>调用参数：</b> {JSON.stringify(e.input_summary?.arguments || {}).slice(0, 300)}</>}
              {e.event_type === 'tool_result' && <><b>执行结果：</b> {e.output_summary?.error || `ok=${e.output_summary?.ok}`}</>}
              {e.event_type === 'agent_handoff' && <><b>交接信息：</b> {JSON.stringify(e.input_summary || {})}</>}
              {['agent_start', 'task_received', 'agent_completed', 'agent_failed', 'human_approval'].includes(e.event_type)
                && JSON.stringify(e.output_summary || {}).slice(0, 300)}
            </div>
          </div>
        })}
        {!shown.length && <div className="empty">暂无事件。提交任务后，真实的工具调用与观察结果会显示在这里。</div>}
      </div>
    </div>
  </>
}

// ---------------------------------------------------------------------------
function ResultTable({ taskId, resultType }: { taskId: string; resultType: string }) {
  const [search, setSearch] = useState('')
  const [limit, setLimit] = useState(25)
  const [offset, setOffset] = useState(0)
  const [sort, setSort] = useState('')
  const key = `table:${taskId}:${resultType}:${search}:${limit}:${offset}`
  const { data, error } = usePolled<Rec>(key, () =>
    get(`/tasks/${taskId}/table?result_type=${encodeURIComponent(resultType)}&limit=${limit}&offset=${offset}&search=${encodeURIComponent(search)}`), 0, !!taskId)
  let rows: Rec[] = data?.rows || []
  if (sort && rows.length) {
    rows = [...rows].sort((a, b) => {
      const x = a[sort], y = b[sort]
      const nx = Number(x), ny = Number(y)
      if (!isNaN(nx) && !isNaN(ny)) return nx - ny
      return String(x ?? '').localeCompare(String(y ?? ''))
    })
  }
  return <>
    <ErrorBox text={error} />
    <div className="toolbar">
      <input type="text" placeholder="搜索表格…" value={search} onChange={e => { setSearch(e.target.value); setOffset(0) }} />
      <select value={limit} onChange={e => { setLimit(Number(e.target.value)); setOffset(0) }}>
        <option value={25}>25 行/页</option><option value={50}>50 行/页</option><option value={100}>100 行/页</option>
      </select>
      <button className="btn ghost small" onClick={() => setOffset(Math.max(0, offset - limit))} disabled={offset === 0}>上一页</button>
      <button className="btn ghost small" onClick={() => setOffset(offset + limit)} disabled={(data?.total ?? 0) <= offset + limit}>下一页</button>
      <span className="muted">共 {data?.total ?? 0} 行 · 第 {offset + 1}–{Math.min(offset + limit, data?.total ?? 0)} 行</span>
      <button className="btn ghost small" onClick={() => downloadCsv(`${resultType}.csv`, data?.columns || [], rows)}
        disabled={!rows.length}>导出当前页 CSV</button>
    </div>
    <div className="table-wrap">
      <table className="data">
        <thead><tr>{(data?.columns || []).map((c: string) =>
          <th key={c} onClick={() => setSort(c)}>{c}{sort === c ? ' ↕' : ''}</th>)}</tr></thead>
        <tbody>{rows.map((r, i) => <tr key={i}>{(data?.columns || []).map((c: string) =>
          <td key={c} title={String(r[c] ?? '')}>{r[c] === null || r[c] === undefined ? '—' : String(r[c])}</td>)}</tr>)}</tbody>
      </table>
      {!rows.length && <div className="empty">暂无该结果表格（可能分析未执行或被 QC 阻止）。</div>}
    </div>
  </>
}

function Results({ taskId }: { taskId: string }) {
  const { data, error } = usePolled<Rec>(`results:${taskId}`,
    () => taskId ? get(`/tasks/${taskId}/results`) : Promise.resolve({} as Rec), 4000)
  const [tab, setTab] = useState('QC Overview')
  // Internal keys stay stable; only the visible labels are translated.
  const TABS: { key: string; label: string }[] = [
    { key: 'QC Overview', label: '质控概览' },
    { key: 'PCA', label: 'PCA 主成分分析' },
    { key: 'Volcano Plot', label: '火山图' },
    { key: 'Heatmap', label: '热图' },
    { key: 'Differential Genes', label: '差异基因' },
    { key: 'GO Enrichment', label: 'GO 富集' },
    { key: 'Reactome Enrichment', label: 'Reactome 富集' },
  ]
  const plots = data?.plots?.plots || {}
  const meta = data?.analysis_metadata || {}
  const qc = data?.qc_report?.report || data?.qc_report || {}
  const enrich = data?.enrichment_summary || {}
  const img = (name: string) => taskId && plots[name]?.png ? fileUrl(taskId, plots[name].png) : ''
  const csv = (name: string) => taskId && plots[name]?.csv ? fileUrl(taskId, plots[name].csv) : ''
  return <>
    <ErrorBox text={error} />
    <div className="grid cols-2">
      <div className="card">
        <h2>分析元数据</h2>
        <KV items={[
          ['分析引擎', meta.engine || '—'], ['引擎版本', meta.engine_version || '—'],
          ['引擎声明', meta.engine_note || '—'],
          ['设计公式', meta.design?.formula || '—'],
          ['检验基因数', meta.summary?.n_genes_tested ?? '—'],
          ['显著基因数', meta.summary?.n_significant ?? '—'],
          ['上调 / 下调', `${meta.summary?.n_upregulated ?? '—'} / ${meta.summary?.n_downregulated ?? '—'}`],
          ['输入 SHA-256', meta.input?.sha256 || '—'],
        ]} />
      </div>
      <div className="card">
        <h2>质控结论</h2>
        <div>{statusTag(qc.status || 'unknown')}</div>
        <ul className="list" style={{ marginTop: 10 }}>
          {(qc.issues || []).slice(0, 8).map((i: Rec, k: number) => <li key={k}>
            <span className={`tag ${i.severity === 'blocker' ? 'danger' : 'warn'}`}>{i.severity}</span>{' '}
            <b>{i.code}</b> · {i.message}</li>)}
          {!qc.issues?.length && <li className="muted">无 QC 问题记录</li>}
        </ul>
        <h3>富集服务状态</h3>
        <div className="muted mono">{JSON.stringify(enrich.services || {})}</div>
      </div>
    </div>
    <div className="card" style={{ marginTop: 16 }}>
      <div className="tabs">{TABS.map(t => <button key={t.key} className={`tab ${tab === t.key ? 'active' : ''}`}
        onClick={() => setTab(t.key)}>{t.label}</button>)}</div>
      {tab === 'QC Overview' && <>
        <div className="plot-grid">
          {['library_size_plot', 'expression_distribution_plot', 'sample_correlation_heatmap', 'sample_distance_heatmap'].map(n =>
            <div className="plot-box" key={n}>{img(n) ? <img src={img(n)} alt={plotLabel(n)} /> : <div className="empty">尚未生成「{plotLabel(n)}」</div>}
              <div className="cap">{plotLabel(n)} · 数据文件：{csv(n) ? <a href={csv(n)}>CSV</a> : '—'}</div></div>)}
        </div>
        <h3>质控报告</h3><pre className="json">{JSON.stringify(qc, null, 2).slice(0, 4000)}</pre>
      </>}
      {tab === 'PCA' && <div className="plot-box">{img('pca_plot') ? <img src={img('pca_plot')} alt="PCA 主成分分析" /> : <div className="empty">尚未生成「PCA 主成分分析」</div>}
        <div className="cap">坐标数据：{csv('pca_plot') ? <a href={csv('pca_plot')}>CSV</a> : '—'}</div></div>}
      {tab === 'Volcano Plot' && <div className="plot-box">{img('volcano_plot') ? <img src={img('volcano_plot')} alt="火山图" /> : <div className="empty">尚未生成「火山图」</div>}
        <div className="cap">绘图数据：{csv('volcano_plot') ? <a href={csv('volcano_plot')}>CSV</a> : '—'}</div></div>}
      {tab === 'Heatmap' && <div className="plot-grid">
        {['differential_gene_heatmap', 'sample_correlation_heatmap'].map(n => <div className="plot-box" key={n}>
          {img(n) ? <img src={img(n)} alt={plotLabel(n)} /> : <div className="empty">尚未生成「{plotLabel(n)}」</div>}
          <div className="cap">{plotLabel(n)} · {csv(n) ? <a href={csv(n)}>CSV</a> : '—'}</div></div>)}
      </div>}
      {tab === 'Differential Genes' && <ResultTable taskId={taskId} resultType="deseq2_results" />}
      {tab === 'GO Enrichment' && <ResultTable taskId={taskId} resultType="go_enrichment" />}
      {tab === 'Reactome Enrichment' && <ResultTable taskId={taskId} resultType="reactome_enrichment" />}
      <h3>全部结果文件</h3>
      <ul className="list">{(data?.artifacts || []).slice(0, 60).map((a: Rec) => <li key={a.id}>
        <a href={fileUrl(taskId, a.file_path)}>{a.result_type}</a>
        <span className="muted mono"> · {a.file_path}</span></li>)}
        {!data?.artifacts?.length && <li className="muted">尚无结果文件</li>}
      </ul>
    </div>
  </>
}

// ---------------------------------------------------------------------------
function Evidence({ taskId }: { taskId: string }) {
  const { data, error } = usePolled<Rec>(`evidence:${taskId}`,
    () => taskId ? get(`/tasks/${taskId}/evidence`) : Promise.resolve({} as Rec), 6000)
  const lit = data?.literature_evidence || {}
  return <>
    <ErrorBox text={error} />
    <div className="grid cols-2">
      <div className="card">
        <h2>候选基因与通路</h2>
        <div className="card-sub">来自真实 PyDESeq2 结果与富集 API 的前 10 项。</div>
        <h3>候选基因</h3>
        <div>{(data?.candidate_genes || []).map((g: string) => <span key={g} className="tag" style={{ marginRight: 6 }}>{g}</span>)}
          {!data?.candidate_genes?.length && <span className="muted">—</span>}</div>
        <h3>关键通路</h3>
        <ul className="list">{(data?.pathways || []).map((p: string, i: number) => <li key={i}>{p}</li>)}
          {!data?.pathways?.length && <li className="muted">—</li>}</ul>
        <h3>证据概览</h3>
        <KV items={[
          ['PubMed 记录数', lit.n_records ?? data?.n_records ?? 0],
          ['支持性 PMID', (lit.supporting_pmids || []).join(', ') || '—'],
          ['不一致 PMID', (lit.contradictory_pmids || []).join(', ') || '—'],
          ['使用 LLM 摘要', String(lit.llm_summaries_used ?? false)],
          ['全文索引', lit.fts_index_path || '—'],
        ]} />
      </div>
      <div className="card">
        <h2>局限性与注意事项</h2>
        <ul className="list">{(lit.limitations || []).map((l: string, i: number) => <li key={i}>• {l}</li>)}
          {!lit.limitations?.length && <li className="muted">尚未进行文献检索</li>}</ul>
        <div className="notice">一篇论文提到某个基因，不等于它证明了当前实验结果；相关性不能解释为因果。</div>
      </div>
    </div>
    <div className="card" style={{ marginTop: 16 }}>
      <h2>文献记录（{data?.n_records || 0} 条）</h2>
      {(data?.records || []).map((r: Rec) => {
        const m = r.metadata || {}
        return <div className="evidence-card" key={r.id}>
          <h4>{r.title || '（无标题）'}</h4>
          <div className="evidence-meta">
            <span>PMID：<a href={r.source_url} target="_blank" rel="noreferrer">{r.source_id}</a></span>
            <span>DOI：{m.doi || '—'}</span><span>发表年份：{m.year || '—'}</span>
            <span>{statusTag(m.evidence_stance || 'neutral')}</span>
            <span className="tag grey">{(m.publication_types || []).slice(0, 3).join(', ')}</span>
            <span>检索时间：{m.retrieved_at || '—'}</span>
          </div>
          <div><b>证据摘要：</b> {r.summary}</div>
          <div className="abstract" style={{ marginTop: 8 }}><b>摘要（PubMed 真实数据）：</b> {(m.abstract || '').slice(0, 900)}</div>
        </div>
      })}
      {!data?.records?.length && <div className="empty">暂无文献记录。配置 NCBI_EMAIL 后重新运行任务可检索真实 PubMed 摘要。</div>}
    </div>
  </>
}

// ---------------------------------------------------------------------------
function Reports({ taskId }: { taskId: string }) {
  const { data, error } = usePolled<Rec>(`report:${taskId}`,
    () => taskId ? get(`/tasks/${taskId}/report`) : Promise.resolve({} as Rec), 6000)
  const { data: logs } = usePolled<Rec>(`logs:${taskId}`,
    () => taskId ? get(`/tasks/${taskId}/logs`) : Promise.resolve({} as Rec), 10000)
  const { data: results } = usePolled<Rec>(`report-results:${taskId}`,
    () => taskId ? get(`/tasks/${taskId}/results`) : Promise.resolve({} as Rec), 20000)
  return <>
    <ErrorBox text={error} />
    <div className="grid cols-2">
      <div className="card">
        <h2>报告文件</h2>
        <ul className="list">{(data?.files || []).map((f: Rec) => <li key={f.id}>
          <a href={fileUrl(taskId, f.report_path)}>
            {REPORT_LABELS[f.report_type] || f.report_type}
          </a>
          <span className="muted mono"> · {f.report_path}</span></li>)}
          {!data?.files?.length && <li className="muted">报告尚未生成</li>}
        </ul>
        <h3>分析参数</h3>
        <pre className="json">{JSON.stringify(results?.analysis_metadata || {}, null, 2).slice(0, 4000)}</pre>
      </div>
      <div className="card">
        <h2>任务执行日志</h2>
        <div className="muted">{logs?.n_lines || 0} 条结构化事件（已脱敏）</div>
        <pre className="json" style={{ maxHeight: 300 }}>{(logs?.lines || []).slice(-40).join('\n')}</pre>
      </div>
    </div>
    <div className="card" style={{ marginTop: 16 }}>
      <h2>Markdown 报告正文</h2>
      <div className="report-view"><pre>{data?.markdown || '报告尚未生成。'}</pre></div>
    </div>
  </>
}

// ---------------------------------------------------------------------------
export default function App() {
  const [page, setPage] = useState<Page>('dashboard')
  const [projectId, setProjectId] = useState<string>(() => localStorage.getItem('br_project') || '')
  const [taskId, setTaskId] = useState<string>(() => localStorage.getItem('br_task') || '')
  const [projects, setProjects] = useState<Rec[]>([])
  const [tasks, setTasks] = useState<Rec[]>([])
  const [config, setConfig] = useState<Rec | null>(null)
  const [loadError, setLoadError] = useState('')
  const [tick, setTick] = useState(0)

  useEffect(() => { localStorage.setItem('br_project', projectId) }, [projectId])
  useEffect(() => { localStorage.setItem('br_task', taskId) }, [taskId])
  useEffect(() => {
    let alive = true
    Promise.all([
      get<Rec[]>('/projects'),
      get<Rec[]>('/tasks'),
      get<Rec>('/config').catch(() => null),
    ]).then(([ps, ts, cfg]) => {
      if (!alive) return
      setProjects(ps)
      setTasks(ts)
      setConfig(cfg)
      setLoadError('')
      // Auto-select existing data so the workbench is usable on first open.
      setProjectId(prev => (prev && ps.some(p => p.id === prev))
        ? prev : (ts.length ? ts[0].project_id : (ps[0]?.id || '')))
      setTaskId(prev => (prev && ts.some(t => t.id === prev)) ? prev : (ts[0]?.id || ''))
    }).catch(e => { if (alive) setLoadError(String(e?.message || e)) })
    return () => { alive = false }
  }, [tick])
  useEffect(() => {
    const id = setInterval(() => {
      get<Rec[]>('/tasks').then(setTasks).catch(() => undefined)
    }, 6000)
    return () => clearInterval(id)
  }, [])

  const open = (p: Page, id?: string) => { if (id) setTaskId(id); setPage(p) }
  const refreshProjects = () => setTick(t => t + 1)
  const current = PAGES.find(p => p.id === page)!
  const projectItems = projects.map(p => ({
    id: p.id, text: p.name, hint: `${p.n_datasets ?? 0} 文件 · ${p.n_tasks ?? 0} 任务`,
  }))
  const taskItems = tasks.filter(t => !projectId || t.project_id === projectId)
    .map(t => ({ id: t.id, text: t.task_name || t.id, hint: t.task_status }))

  return <div className="app">
    <nav className="sidebar">
      <div className="brand">
        <div className="brand-mark">BR</div>
        <div><div className="brand-name">BioResearch Agent</div><div className="brand-sub">多智能体 RNA-seq 科研工作台</div></div>
      </div>
      {PAGES.map(p => <button key={p.id} className={`nav-item ${page === p.id ? 'active' : ''}`}
        onClick={() => setPage(p.id)}>
        <span className="nav-icon">▪</span><span className="nav-label">{p.label}</span>
      </button>)}
      <div className="sidebar-foot">ReAct · LangGraph · PyDESeq2<br />SQLite 检查点 · 原生 Windows 11</div>
    </nav>
    <div className="main">
      <header className="topbar">
        <h1>{current.label} <span className="muted">/ {current.hint}</span></h1>
        <div className="selectors">
          <Picker label="项目" value={projectId} items={projectItems} placeholder="选择项目…"
            onSelect={id => {
              setProjectId(id)
              const first = tasks.find(t => t.project_id === id)
              setTaskId(first?.id || '')
            }} />
          <Picker label="任务" value={taskId} items={taskItems} placeholder="选择任务…"
            onSelect={id => setTaskId(id)} />
          {config && <span className={`tag ${config.llm_configured ? 'ok' : 'warn'}`}>
            大语言模型 {config.llm_configured ? '已配置' : '确定性策略'}</span>}
          {config && <span className={`tag ${config.galaxy_configured ? 'ok' : 'grey'}`}>
            Galaxy {config.galaxy_configured ? '已配置' : '未配置'}</span>}
        </div>
      </header>
      <div className="content">
        {loadError && <div className="notice danger">无法加载后端数据：{loadError}。请确认后端已在 127.0.0.1:8000 运行。</div>}
        {!taskId && page !== 'dashboard' && page !== 'projects' &&
          <div className="notice info">请先在顶部选择项目和任务；若列表为空，请先创建项目并上传数据。
            <button className="btn ghost small" style={{ marginLeft: 10 }}
              onClick={() => setPage('projects')}>前往项目管理</button>
          </div>}
        {page === 'dashboard' && <Dashboard config={config} onOpen={open} />}
        {page === 'projects' && <Projects projectId={projectId} setProjectId={setProjectId} refreshProjects={refreshProjects} />}
        {page === 'workspace' && <Workspace projectId={projectId} taskId={taskId} setTaskId={setTaskId} setPage={setPage} />}
        {page === 'trace' && <Trace taskId={taskId} />}
        {page === 'results' && <Results taskId={taskId} />}
        {page === 'evidence' && <Evidence taskId={taskId} />}
        {page === 'reports' && <Reports taskId={taskId} />}
      </div>
    </div>
  </div>
}
