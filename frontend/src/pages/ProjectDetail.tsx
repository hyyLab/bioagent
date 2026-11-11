import { useCallback, useEffect, useState } from 'react'
import { Link, useNavigate, useParams, useSearchParams } from 'react-router-dom'
import { api } from '../api'
import { DatasetInfo, ProjectDetail, Task } from '../types'
import { StatusBadge } from '../components/StatusBadge'

export function ProjectDetailPage() {
  const { id } = useParams()
  const [proj, setProj] = useState<ProjectDetail | null>(null)
  const [fileType, setFileType] = useState('count_matrix')
  const [files, setFiles] = useState<FileList | null>(null)
  const [msg, setMsg] = useState('')
  const [err, setErr] = useState('')
  const [rq, setRq] = useState('')
  const nav = useNavigate()
  const [sp] = useSearchParams()

  const load = useCallback(() => {
    if (id) api.getProject(id).then(setProj).catch((e) => setErr(String(e)))
  }, [id])
  useEffect(() => { load(); const t = setInterval(load, 4000); return () => clearInterval(t) }, [load])

  if (!proj) return <div className="empty-hint">{err || '加载中...'}</div>

  const upload = async () => {
    if (!files || !files.length) return
    setMsg('上传中...')
    try {
      await api.uploadDatasets(proj.id, Array.from(files), fileType)
      setMsg('上传成功'); setFiles(null)
      load()
    } catch (e: any) { setErr(e.message) }
  }

  const createTask = async () => {
    if (rq.trim().length < 4) { setErr('请描述研究问题'); return }
    try {
      const t = await api.createTask({
        project_id: proj.id,
        research_question: rq.trim(),
        task_name: rq.trim().slice(0, 60),
        group_column: 'condition',
        control_label: 'control',
        treatment_label: 'treated',
        batch_column: '',
      })
      nav(`/workspace?task=${t.id}`)
    } catch (e: any) { setErr(e.message) }
  }

  return (
    <>
      <div className="page-header">
        <div>
          <h1>{proj.name}</h1>
          <div className="sub">{proj.organism || '未指定物种'}{proj.description ? ` · ${proj.description}` : ''}</div>
        </div>
        <Link to="/projects" className="btn">返回列表</Link>
      </div>
      {err && <div className="card" style={{ color: 'var(--red)' }}>{err}</div>}
      {sp.get('task') && (
        <div className="card" style={{ background: '#eff6ff', borderColor: '#bfdbfe' }}>
          <Link to={`/workspace?task=${sp.get('task')}`}>打开刚创建的任务 Workspace →</Link>
        </div>
      )}

      <div className="two-col">
        <div className="card">
          <h3>数据文件 <span className="hint">count matrix / metadata / FASTQ</span></h3>
          {proj.datasets.length === 0 && <div className="empty-hint">尚未上传数据</div>}
          {proj.datasets.map((d: DatasetInfo) => (
            <div key={d.id} style={{ display: 'flex', justifyContent: 'space-between', padding: '7px 0', borderBottom: '1px solid #f1f5f9', alignItems: 'center' }}>
              <div>
                <span className="mono">{d.file_name}</span>
                <div className="muted" style={{ fontSize: 12 }}>
                  <span className={`badge ${(FILE_TYPE_COLORS as any)[d.file_type] || 'gray'}`} style={{ marginRight: 8 }}>{d.file_type}</span>
                  {(d.file_size / 1024).toFixed(1)} KB · sha256 {d.sha256?.slice(0, 10)}…
                </div>
              </div>
              <PreviewBtn datasetId={d.id} />
            </div>
          ))}
          <div style={{ borderTop: '1px solid var(--border)', marginTop: 12, paddingTop: 12 }}>
            <div style={{ display: 'flex', gap: 8, marginBottom: 8, flexWrap: 'wrap' }}>
              <select style={{ maxWidth: 180 }} value={fileType} onChange={(e) => setFileType(e.target.value)}>
                <option value="count_matrix">count matrix（原始计数）</option>
                <option value="metadata">sample metadata</option>
                <option value="fastq">FASTQ R1/单端</option>
                <option value="fastq_r2">FASTQ R2</option>
              </select>
              <input type="file" multiple onChange={(e) => setFiles(e.target.files)} />
              <button className="btn primary" onClick={upload}>上传</button>
            </div>
            {msg && <span className="muted">{msg}</span>}
          </div>
        </div>

        <div className="card">
          <h3>发起研究任务 <span className="hint">自然语言描述研究目的</span></h3>
          <textarea rows={5} value={rq} onChange={(e) => setRq(e.target.value)}
            placeholder={'例如：我想研究某种药物对人类细胞基因表达的影响。我已经准备好了 RNA-seq 数据，请比较处理组和对照组的差异表达基因，分析受到影响的主要生物学通路，并检索相关文献。'} />
          <div style={{ display: 'flex', gap: 8, marginTop: 10 }}>
            <button className="btn primary" onClick={createTask}>创建研究任务</button>
            <span className="muted" style={{ fontSize: 12.5, alignSelf: 'center' }}>
              Supervisor 将调度 5 个专业 Agent 完成规划、质检、分析、文献与审核
            </span>
          </div>
          <h3 style={{ marginTop: 20 }}>历史任务</h3>
          {proj.tasks.length === 0 && <div className="empty-hint">暂无任务</div>}
          {proj.tasks.map((t: Task) => (
            <div key={t.id} style={{ display: 'flex', justifyContent: 'space-between', padding: '8px 0', borderBottom: '1px solid #f1f5f9', gap: 8 }}>
              <Link to={`/workspace?task=${t.id}`} className="ellipsis" style={{ color: 'var(--text)', textDecoration: 'none' }}>{t.task_name}</Link>
              <StatusBadge status={t.task_status} pulse />
            </div>
          ))}
        </div>
      </div>
    </>
  )
}

const FILE_TYPE_COLORS: Record<string, string> = {
  count_matrix: 'green', metadata: 'blue', fastq: 'amber', fastq_r2: 'amber',
}

function PreviewBtn({ datasetId }: { datasetId: string }) {
  const [open, setOpen] = useState(false)
  const [data, setData] = useState<any>(null)
  const load = async () => {
    const d = await api.previewDataset(datasetId)
    setData(d); setOpen(true)
  }
  return (
    <>
      <button className="btn sm" onClick={() => (open ? setOpen(false) : load())}>{open ? '收起' : '预览'}</button>
      {open && (
        <div style={{ marginTop: 8, overflowX: 'auto' }}>
          {data?.kind === 'fastq' && (
            <pre className="mono" style={{ background: '#f8fafc', padding: 8, borderRadius: 6, maxHeight: 160, overflow: 'auto' }}>
              {(data.lines || []).slice(0, 12).join('\n')}
            </pre>
          )}
          {data?.kind === 'table' && !data.error && (
            <table className="data-table">
              <thead><tr>{data.columns.map((c: string) => <th key={c}>{c}</th>)}</tr></thead>
              <tbody>
                {data.rows.map((r: string[], i: number) => (
                  <tr key={i}>{r.map((v, j) => <td key={j} className="mono">{v}</td>)}</tr>
                ))}
              </tbody>
            </table>
          )}
          {data?.error && <div style={{ color: 'var(--red)', fontSize: 12.5 }}>{data.error}</div>}
        </div>
      )}
    </>
  )
}
