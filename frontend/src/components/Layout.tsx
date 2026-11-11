import { useEffect, useState } from 'react'
import { NavLink, useNavigate } from 'react-router-dom'
import { api } from '../api'
import type { Health } from '../types'

export function Layout({ children }: { children: React.ReactNode }) {
  const [health, setHealth] = useState<Health | null>(null)
  const nav = useNavigate()
  useEffect(() => {
    api.health().then(setHealth).catch(() => {})
    const t = setInterval(() => api.health().then(setHealth).catch(() => {}), 15000)
    return () => clearInterval(t)
  }, [])
  return (
    <div className="app">
      <aside className="sidebar">
        <div className="logo" style={{ cursor: 'pointer' }} onClick={() => nav('/')}>
          🧬 BioResearch Agent
          <small>ReAct · Multi-Agent 科研工作流</small>
        </div>
        <nav className="nav">
          <NavLink to="/" end>📊 Dashboard</NavLink>
          <NavLink to="/projects">📁 Projects</NavLink>
          <NavLink to="/tasks">🗂️ Tasks</NavLink>
        </nav>
        <div className="health">
          <div><b>LLM</b> {health?.llm_mode || '...'}</div>
          <div><b>Galaxy</b> {health?.galaxy_configured ? `已配置 ${health.galaxy_url}` : '未配置 (CONFIG_REQUIRED)'}</div>
          <div><b>Env</b> {health?.app_env || '-'}</div>
        </div>
      </aside>
      <main className="main"><div className="page">{children}</div></main>
    </div>
  )
}
