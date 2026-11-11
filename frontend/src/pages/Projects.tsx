import { useEffect, useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { api } from '../api'
import { Project } from '../types'

export function ProjectsPage() {
  const [projects, setProjects] = useState<Project[]>([])
  const [name, setName] = useState('')
  const [organism, setOrganism] = useState('Homo sapiens')
  const [desc, setDesc] = useState('')
  const [err, setErr] = useState('')
  const nav = useNavigate()

  const load = () => api.listProjects().then(setProjects).catch((e) => setErr(String(e)))
  useEffect(() => { load() }, [])

  const create = async () => {
    if (!name.trim()) return
    try {
      const p = await api.createProject({ name: name.trim(), description: desc, organism })
      setName(''); setDesc('')
      nav(`/projects/${p.id}`)
    } catch (e: any) { setErr(e.message) }
  }

  return (
    <>
      <div className="page-header"><div><h1>Projects</h1><div className="sub">管理科研项目与实验数据</div></div></div>
      <div className="two-col">
        <div className="card">
          <h3>全部项目</h3>
          {projects.length === 0 && <div className="empty-hint">还没有项目</div>}
          {projects.map((p) => (
            <div key={p.id} style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', padding: '10px 0', borderBottom: '1px solid #f1f5f9' }}>
              <div>
                <Link to={`/projects/${p.id}`} style={{ color: 'var(--accent)', textDecoration: 'none', fontWeight: 600 }}>{p.name}</Link>
                <div className="muted" style={{ fontSize: 12.5, marginTop: 2 }}>
                  {p.organism || '未指定物种'} · {p.n_datasets ?? 0} 个数据文件 · {p.n_tasks ?? 0} 个任务
                </div>
              </div>
              <button className="btn sm danger" onClick={async () => {
                if (confirm(`确认删除项目 ${p.name}？数据文件与任务记录将一并删除。`)) {
                  await api.deleteProject(p.id); load()
                }
              }}>删除</button>
            </div>
          ))}
        </div>
        <div className="card">
          <h3>创建项目</h3>
          <label className="field"><span>项目名称 *</span>
            <input type="text" value={name} onChange={(e) => setName(e.target.value)} placeholder="例如：药物X处理 HepG2 细胞 RNA-seq" />
          </label>
          <label className="field"><span>物种</span>
            <select value={organism} onChange={(e) => setOrganism(e.target.value)}>
              <option>Homo sapiens</option>
              <option>Mus musculus</option>
              <option>Rattus norvegicus</option>
              <option>Danio rerio</option>
            </select>
          </label>
          <label className="field"><span>描述</span>
            <textarea value={desc} onChange={(e) => setDesc(e.target.value)} rows={3} placeholder="实验背景、处理条件、样本信息等" />
          </label>
          {err && <div style={{ color: 'var(--red)', fontSize: 12.5, marginBottom: 8 }}>{err}</div>}
          <button className="btn primary" onClick={create}>创建项目</button>
        </div>
      </div>
    </>
  )
}
