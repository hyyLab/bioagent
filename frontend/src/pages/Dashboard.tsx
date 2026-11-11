import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { api } from '../api'
import { Dashboard, STATUS_COLORS, STATUS_LABELS } from '../types'
import { StatusBadge } from '../components/StatusBadge'

export function DashboardPage() {
  const [data, setData] = useState<Dashboard | null>(null)
  useEffect(() => {
    api.dashboard().then(setData).catch(() => {})
    const t = setInterval(() => api.dashboard().then(setData).catch(() => {}), 5000)
    return () => clearInterval(t)
  }, [])
  if (!data) return <div className="empty-hint">加载中...</div>
  const running = (data.tasks_by_status['running'] || 0) + (data.tasks_by_status['waiting_remote'] || 0)
  const done = data.tasks_by_status['completed'] || 0
  const waiting = (data.tasks_by_status['waiting_approval'] || 0) + (data.tasks_by_status['waiting_user'] || 0)
    + (data.tasks_by_status['waiting_upload_auth'] || 0)
  return (
    <>
      <div className="page-header">
        <div>
          <h1>Dashboard</h1>
          <div className="sub">科研项目与分析任务总览</div>
        </div>
        <Link to="/projects" className="btn primary">进入项目</Link>
      </div>
      <div className="stat-grid">
        <div className="stat"><div className="num">{data.n_projects}</div><div className="label">项目数量</div></div>
        <div className="stat"><div className="num">{running}</div><div className="label">运行中的分析任务</div></div>
        <div className="stat"><div className="num">{waiting}</div><div className="label">等待人工确认</div></div>
        <div className="stat"><div className="num">{done}</div><div className="label">已完成任务</div></div>
        <div className="stat"><div className="num">{data.n_tasks}</div><div className="label">任务总数</div></div>
      </div>
      <div className="two-col">
        <div className="card">
          <h3>最近项目</h3>
          {data.recent_projects.length === 0 && <div className="empty-hint">还没有项目，先创建一个吧</div>}
          {data.recent_projects.map((p) => (
            <div key={p.id} style={{ display: 'flex', justifyContent: 'space-between', padding: '8px 0', borderBottom: '1px solid #f1f5f9' }}>
              <Link to={`/projects/${p.id}`} style={{ color: 'var(--accent)', textDecoration: 'none' }}>{p.name}</Link>
              <span className="muted">{p.organism || '-'} · {(p.created_at || '').slice(0, 10)}</span>
            </div>
          ))}
        </div>
        <div className="card">
          <h3>最近任务 <span className="hint">Agent 工作状态实时更新</span></h3>
          {data.recent_tasks.length === 0 && <div className="empty-hint">暂无任务</div>}
          {data.recent_tasks.map((t) => (
            <div key={t.id} style={{ display: 'flex', justifyContent: 'space-between', padding: '8px 0', borderBottom: '1px solid #f1f5f9', gap: 8 }}>
              <Link to={`/workspace?task=${t.id}`} style={{ color: 'var(--text)', textDecoration: 'none' }} className="ellipsis">{t.task_name}</Link>
              <StatusBadge status={t.task_status} />
            </div>
          ))}
        </div>
      </div>
      <div className="card">
        <h3>任务状态分布</h3>
        <div style={{ display: 'flex', gap: 14, flexWrap: 'wrap' }}>
          {Object.entries(data.tasks_by_status).map(([k, v]) => (
            <span key={k} className={`badge ${STATUS_COLORS[k] || 'gray'}`}>{STATUS_LABELS[k] || k}: {v}</span>
          ))}
          {Object.keys(data.tasks_by_status).length === 0 && <span className="muted">暂无任务</span>}
        </div>
      </div>
    </>
  )
}
