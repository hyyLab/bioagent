import { STATUS_COLORS, STATUS_LABELS } from '../types'

export function StatusBadge({ status, pulse = false }: { status: string; pulse?: boolean }) {
  const color = STATUS_COLORS[status] || 'gray'
  const label = STATUS_LABELS[status] || status
  const live = status === 'running' || status === 'waiting_remote'
  return (
    <span className={`badge ${color}`}>
      <span className={`dot ${pulse && live ? 'pulse' : ''}`} />
      {label}
    </span>
  )
}
