import React, { useEffect, useMemo, useRef, useState } from 'react'

// Generic data table: search + sort + pagination + CSV download.
export interface Column<T> {
  key: string
  label: string
  render?: (row: T) => React.ReactNode
  sortable?: boolean
  mono?: boolean
}

interface Props<T> {
  columns: Column<T>[]
  rows: T[]
  pageSize?: number
  csvName?: string
  searchPlaceholder?: string
  emptyText?: string
}

export function DataTable<T extends Record<string, any>>({
  columns, rows, pageSize = 12, csvName, searchPlaceholder = '搜索...', emptyText = '暂无数据',
}: Props<T>) {
  const [query, setQuery] = useState('')
  const [sortKey, setSortKey] = useState<string | null>(null)
  const [sortDir, setSortDir] = useState<1 | -1>(1)
  const [page, setPage] = useState(0)

  const filtered = useMemo(() => {
    if (!query.trim()) return rows
    const q = query.toLowerCase()
    return rows.filter((r) => columns.some((c) => String(r[c.key] ?? '').toLowerCase().includes(q)))
  }, [rows, query, columns])

  const sorted = useMemo(() => {
    if (!sortKey) return filtered
    return [...filtered].sort((a, b) => {
      const av = a[sortKey], bv = b[sortKey]
      const an = typeof av === 'number' ? av : parseFloat(av)
      const bn = typeof bv === 'number' ? bv : parseFloat(bv)
      if (!isNaN(an) && !isNaN(bn) && av !== '' && bv !== '') return (an - bn) * sortDir
      return String(av ?? '').localeCompare(String(bv ?? '')) * sortDir
    })
  }, [filtered, sortKey, sortDir])

  const pages = Math.max(1, Math.ceil(sorted.length / pageSize))
  const pageRows = sorted.slice(page * pageSize, (page + 1) * pageSize)

  const downloadCsv = () => {
    const esc = (v: unknown) => `"${String(v ?? '').replace(/"/g, '""')}"`
    const csv = [columns.map((c) => esc(c.label)).join(',')]
      .concat(sorted.map((r) => columns.map((c) => esc(r[c.key])).join(',')))
      .join('\n')
    const blob = new Blob(['\ufeff' + csv], { type: 'text/csv;charset=utf-8' })
    const a = document.createElement('a')
    a.href = URL.createObjectURL(blob)
    a.download = `${csvName || 'export'}.csv`
    a.click()
    URL.revokeObjectURL(a.href)
  }

  return (
    <div>
      <div className="table-toolbar">
        <input type="search" placeholder={searchPlaceholder} value={query}
               onChange={(e) => { setQuery(e.target.value); setPage(0) }} />
        <span className="muted" style={{ fontSize: 12.5 }}>{sorted.length} 行</span>
        {csvName && (
          <button className="btn sm" onClick={downloadCsv}>下载 CSV</button>
        )}
      </div>
      <div style={{ overflowX: 'auto' }}>
        <table className="data-table">
          <thead>
            <tr>
              {columns.map((c) => (
                <th key={c.key} onClick={() => {
                  if (sortKey === c.key) setSortDir((d) => (d === 1 ? -1 : 1))
                  else { setSortKey(c.key); setSortDir(1) }
                }}>
                  {c.label}{sortKey === c.key ? (sortDir === 1 ? ' ↑' : ' ↓') : ''}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {pageRows.map((r, i) => (
              <tr key={i}>
                {columns.map((c) => (
                  <td key={c.key} className={c.mono ? 'mono' : ''}>
                    {c.render ? c.render(r) : String(r[c.key] ?? '')}
                  </td>
                ))}
              </tr>
            ))}
            {pageRows.length === 0 && (
              <tr><td colSpan={columns.length}><div className="empty-hint">{emptyText}</div></td></tr>
            )}
          </tbody>
        </table>
      </div>
      {pages > 1 && (
        <div className="pager">
          <button className="btn sm" disabled={page === 0} onClick={() => setPage(page - 1)}>上一页</button>
          <span>第 {page + 1} / {pages} 页</span>
          <button className="btn sm" disabled={page >= pages - 1} onClick={() => setPage(page + 1)}>下一页</button>
        </div>
      )}
    </div>
  )
}

// Minimal markdown renderer (headings, tables, bold, code, lists, quotes).
export function Markdown({ text }: { text: string }) {
  const html = useMemo(() => {
    const lines = text.split('\n')
    const out: string[] = []
    let inTable = false
    const esc = (s: string) => s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
    const inline = (s: string) => esc(s)
      .replace(/\*\*(.+?)\*\*/g, '<b>$1</b>')
      .replace(/`([^`]+)`/g, '<code>$1</code>')
      .replace(/\[([^\]]+)\]\(([^)]+)\)/g, '<a href="$2" target="_blank" rel="noreferrer">$1</a>')
    const flushTable = () => { if (inTable) { out.push('</table>'); inTable = false } }
    for (const raw of lines) {
      const line = raw.replace(/\s+$/, '')
      if (line.startsWith('|')) {
        const cells = line.split('|').slice(1, -1).map((c) => c.trim())
        if (cells.every((c) => /^:?-{3,}:?$/.test(c))) continue
        if (!inTable) { out.push('<table>'); inTable = true }
        out.push(`<tr>${cells.map((c) => `<td>${inline(c)}</td>`).join('')}</tr>`)
        continue
      }
      flushTable()
      if (line.startsWith('# ')) out.push(`<h1>${inline(line.slice(2))}</h1>`)
      else if (line.startsWith('## ')) out.push(`<h2>${inline(line.slice(3))}</h2>`)
      else if (line.startsWith('### ')) out.push(`<h3>${inline(line.slice(4))}</h3>`)
      else if (line.startsWith('> ')) out.push(`<blockquote>${inline(line.slice(2))}</blockquote>`)
      else if (/^\s*[-*]\s+/.test(line)) out.push(`<div>• ${inline(line.replace(/^\s*[-*]\s+/, ''))}</div>`)
      else if (!line.trim()) out.push('<div style="height:6px"></div>')
      else out.push(`<div>${inline(line)}</div>`)
    }
    flushTable()
    return out.join('\n')
  }, [text])
  return <div className="md-body" dangerouslySetInnerHTML={{ __html: html }} />
}

export function useSSE(taskId: string | null, onEvent: (ev: any) => void, enabled = true) {
  const ref = useRef<EventSource | null>(null)
  const cb = useRef(onEvent)
  cb.current = onEvent
  useEffect(() => {
    if (!taskId || !enabled) return
    const es = new EventSource(`/api/tasks/${taskId}/events/stream`)
    ref.current = es
    es.onmessage = (m) => {
      try { cb.current(JSON.parse(m.data)) } catch { /* ignore */ }
    }
    es.onerror = () => { /* browser auto-reconnects */ }
    return () => { es.close(); ref.current = null }
  }, [taskId, enabled])
}
