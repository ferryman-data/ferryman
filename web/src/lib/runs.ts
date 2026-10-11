import type { Run } from '../api/client'

// FAILED is retryable; CONFIG_ERROR is terminal — distinct colors aid triage.
export function statusClass(status: string): string {
  switch (status) {
    case 'SUCCEEDED':
      return 'pill ok'
    case 'FAILED':
      return 'pill fail'
    case 'CONFIG_ERROR':
      return 'pill config'
    case 'CANCELLED':
      return 'pill cancelled'
    default:
      return 'pill running' // QUEUED / CLAIMED / RUNNING / STAGED / MERGING
  }
}

export function statusLabel(status: string): string {
  const s = status.replace(/_/g, ' ').toLowerCase()
  return s.charAt(0).toUpperCase() + s.slice(1)
}

const ACTIVE = new Set(['QUEUED', 'CLAIMED', 'RUNNING', 'STAGED', 'MERGING'])

export function isActive(status: string): boolean {
  return ACTIVE.has(status)
}

export function isRetryable(status: string): boolean {
  return status === 'FAILED'
}

export function formatBetween(startIso: string | null, endIso: string | null): string {
  if (!startIso || !endIso) return '—'
  const ms = new Date(endIso).getTime() - new Date(startIso).getTime()
  if (!Number.isFinite(ms) || ms < 0) return '—'
  const s = Math.round(ms / 1000)
  if (s < 60) return `${s}s`
  return `${Math.floor(s / 60)}m ${s % 60}s`
}

export function formatDuration(run: Run): string {
  if (!run.started_at) return '—'
  return formatBetween(run.started_at, run.completed_at ?? new Date().toISOString())
}

// Pipeline status (distinct from run status): PAUSED is a deliberate state, so it
// reads warn-orange rather than the muted grey used for inert states.
export function pipelineStatusClass(status: string): string {
  const u = status.toUpperCase()
  if (u === 'ACTIVE' || u === 'ENABLED') return 'pill ok'
  if (u.includes('ERROR') || u === 'FAILED') return 'pill fail'
  if (u === 'PAUSED') return 'pill paused'
  if (u === 'DISABLED') return 'pill disabled'
  return 'pill cancelled'
}
