// API client. All calls go to same-origin /api (dev: vite proxy -> FastAPI).
// The base can be overridden for separate deployments via VITE_API_BASE.
const BASE = import.meta.env.VITE_API_BASE || ''

async function http<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`${BASE}${path}`, init)
  if (!res.ok) {
    let detail = res.statusText
    try {
      const body = await res.json()
      detail = body.detail || JSON.stringify(body)
    } catch { /* keep statusText */ }
    throw new Error(`${res.status}: ${detail}`)
  }
  return res.json() as Promise<T>
}

export const api = {
  health: () => http<import('./types').Health>('/api/health'),
  dashboard: () => http<import('./types').Dashboard>('/api/dashboard'),

  listProjects: () => http<import('./types').Project[]>('/api/projects'),
  createProject: (data: { name: string; description?: string; organism?: string }) =>
    http<{ id: string }>('/api/projects', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(data),
    }),
  getProject: (id: string) => http<import('./types').ProjectDetail>(`/api/projects/${id}`),
  deleteProject: (id: string) => http<{ deleted: string }>(`/api/projects/${id}`, { method: 'DELETE' }),

  uploadDatasets: (projectId: string, files: File[], fileType: string) => {
    const fd = new FormData()
    files.forEach((f) => fd.append('files', f))
    return http<import('./types').DatasetInfo[]>(`/api/projects/${projectId}/datasets?file_type=${fileType}`, {
      method: 'POST', body: fd,
    })
  },
  getDataset: (id: string) => http<import('./types').DatasetInfo>(`/api/datasets/${id}`),
  previewDataset: (id: string) =>
    http<{ kind: string; columns?: string[]; rows?: string[][]; n_rows?: number; n_cols?: number; lines?: string[]; error?: string }>(`/api/datasets/${id}/preview`),

  createTask: (data: Record<string, unknown>) =>
    http<import('./types').Task>('/api/tasks', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(data),
    }),
  listTasks: (projectId?: string) =>
    http<import('./types').Task[]>(`/api/tasks${projectId ? `?project_id=${projectId}` : ''}`),
  getTask: (id: string) => http<import('./types').Task>(`/api/tasks/${id}`),
  approve: (id: string, comment = '') =>
    http<{ status: string }>(`/api/tasks/${id}/approve?comment=${encodeURIComponent(comment)}`, { method: 'POST' }),
  reject: (id: string, comment = '') =>
    http<{ status: string }>(`/api/tasks/${id}/reject?comment=${encodeURIComponent(comment)}`, { method: 'POST' }),
  cancel: (id: string) =>
    http<{ status: string }>(`/api/tasks/${id}/cancel`, { method: 'POST' }),
  provideInput: (id: string, answer: string) =>
    http<{ status: string }>(`/api/tasks/${id}/input`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ answer }),
    }),
  authorizeUpload: (id: string, decision: 'authorized' | 'denied', targetUrl: string, fileNames: string[]) =>
    http<Record<string, unknown>>(`/api/tasks/${id}/authorize-upload`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ decision, target_url: targetUrl, file_names: fileNames }),
    }),

  agents: (id: string) => http<{ agents: import('./types').AgentSummary[] }>(`/api/tasks/${id}/agents`),
  events: (id: string, afterId = 0) => http<import('./types').AgentEvent[]>(`/api/tasks/${id}/events?after_id=${afterId}`),
  logs: (id: string) => http<string>(`/api/tasks/${id}/logs`),
  results: (id: string) => http<Record<string, import('./types').ResultFile[]>>(`/api/tasks/${id}/results`),
  evidence: (id: string) => http<import('./types').Evidence[]>(`/api/tasks/${id}/evidence`),
  report: (id: string) => http<import('./types').ReportInfo[]>(`/api/tasks/${id}/report`),

  fileUrl: (path: string) => `${BASE}/api/files/${path}`,
}

export function fileText(url: string): Promise<string> {
  return fetch(url).then((r) => r.text())
}
