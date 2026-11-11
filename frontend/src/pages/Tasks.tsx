import { useEffect, useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { api } from '../api'
import { Task } from '../types'
import { StatusBadge } from '../components/StatusBadge'

export function TasksPage() {
  const [tasks, setTasks] = useState<Task[]>([])
  useEffect(() => {
    api.listTasks().then(setTasks).catch(() => {})
    const t = setInterval(() => api.listTasks().then(setTasks).catch(() => {}), 5000)
    return () => clearInterval(t)
  }, [])
  return (
    <>
      <div className="page-header"><div><h1>Tasks</h1><div className="sub">全部研究任务</div></div></div>
      <div className="card">
        {tasks.length === 0 && <div className="empty-hint">暂无任务</div>}
        {tasks.map((t) => (
          <div key={t.id} style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', padding: '10px 0', borderBottom: '1px solid #f1f5f9', gap: 10 }}>
            <div style={{ minWidth: 0 }}>
              <Link to={`/workspace?task=${t.id}`} style={{ color: 'var(--accent)', textDecoration: 'none', fontWeight: 600 }}>{t.task_name}</Link>
              <div className="muted ellipsis" style={{ fontSize: 12.5, marginTop: 2 }}>{t.research_question.slice(0, 90)}</div>
              <div className="muted mono" style={{ fontSize: 11.5, marginTop: 2 }}>stage: {t.current_stage} · id: {t.id}</div>
            </div>
            <StatusBadge status={t.task_status} pulse />
          </div>
        ))}
      </div>
    </>
  )
}
