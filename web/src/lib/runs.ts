import type { Run } from '../api/client'
import { VIEWER_CLOCK } from './clock'

// FAILED is retryable; CONFIG_ERROR is terminal — distinct colors aid triage.
export function statusClass(status: string): string {
  switch (status) {
    case 'SUCCEEDED':
      return 'pill ok'
    case 'FAILED':
      return 'pill fail'
    case 'CONFIG_ERROR':
      return 'pill config'
    case 'CANCELED':
      return 'pill canceled'
    default:
      return 'pill running' // QUEUED / CLAIMED / RUNNING / STAGED / MERGING
  }
}

export function statusLabel(status: string): string {
  const s = status.replace(/_/g, ' ').toLowerCase()
  return s.charAt(0).toUpperCase() + s.slice(1)
}

// The stages of a run in flight, in order. The worker moves a run through them one by one.
export const STAGES = ['QUEUED', 'CLAIMED', 'RUNNING', 'STAGED', 'MERGING']

const ACTIVE = new Set(STAGES)

export function isActive(status: string): boolean {
  return ACTIVE.has(status)
}

// What a list of runs is narrowed to, as the Pipelines page narrows its own: a run under way is
// Running whatever its stage, and a run that stopped on an error is Failed whichever kind.
export const RUN_FILTERS: { value: string; label: string; statuses: string[] }[] = [
  { value: 'running', label: 'Running', statuses: STAGES },
  { value: 'succeeded', label: 'Succeeded', statuses: ['SUCCEEDED'] },
  { value: 'failed', label: 'Failed', statuses: ['FAILED', 'CONFIG_ERROR'] },
  { value: 'canceled', label: 'Canceled', statuses: ['CANCELED'] },
]

// The statuses a filter's value asks the API for; none for no filter, or a value it doesn't know.
export const filterStatuses = (value: string): string[] | undefined =>
  RUN_FILTERS.find((f) => f.value === value)?.statuses

// The most a list of runs may be asked to leave out by rows or by seconds (the API's _MAX_FLOOR).
export const MAX_RUN_FLOOR = 2 ** 31 - 1

// A floor as the address holds it: a whole number the API takes, else none. Anything else in an
// address typed or pasted is no filter, as a page that is no number is the first.
export function runFloor(text: string): number | undefined {
  if (!/^\d+$/.test(text)) return undefined
  const floor = Number(text)
  return floor <= MAX_RUN_FLOOR ? floor : undefined
}

export function isRetryable(status: string): boolean {
  return status === 'FAILED'
}

const TRACEBACK = 'Traceback (most recent call last):'

// The executor stores traceback.format_exc(). Its last exception line is the one that says
// what went wrong; a config error's message is written for the user, so it stands alone.
export function errorHeadline(message: string): string {
  const lines = message.split('\n')
  const start = lines.map((l) => l.startsWith(TRACEBACK)).lastIndexOf(true)
  const line =
    start === -1
      ? lines.find((l) => l.trim())
      : lines.slice(start + 1).find((l) => l.trim() && !/^\s/.test(l))
  if (!line) return message.trim()
  const m = /^(?:[A-Za-z_][\w]*\.)*([A-Za-z_]\w*): (.*)$/.exec(line.trim())
  if (start === -1 || !m) return line.trim()
  return m[1] === 'PipelineConfigError' ? m[2] : `${m[1]}: ${m[2]}`
}

// To the second, with the time zone, for an expanded row: the row's minute is enough to scan, not
// to match a log line. One form for every "exact time" (runs, the audit log).
export function exactWhen(iso: string | null): string {
  if (!iso) return '—'
  return new Date(iso).toLocaleString('en-US', { dateStyle: 'medium', timeStyle: 'long', ...VIEWER_CLOCK })
}

export function shortWhen(iso: string | null): string {
  if (!iso) return '—'
  return new Date(iso).toLocaleString('en-US', {
    month: 'short',
    day: 'numeric',
    hour: 'numeric',
    minute: '2-digit',
    ...VIEWER_CLOCK,
  })
}

export function relativeTime(iso: string | null, now: Date = new Date()): string {
  if (!iso) return '—'
  const s = Math.max(0, Math.round((now.getTime() - new Date(iso).getTime()) / 1000))
  if (s < 60) return 'just now'
  if (s < 3600) return `${Math.floor(s / 60)}m ago`
  if (s < 86400) return `${Math.floor(s / 3600)}h ago`
  return `${Math.floor(s / 86400)}d ago`
}

// The most a connection's limit on runs at once may be (the API's MaxConcurrentRuns).
export const MAX_CONCURRENT_RUNS = 1000

// Why a queued run has not started, when it is a connection's limit that holds it.
export function waitingLine(run: Run): string | null {
  const on = run.waiting_on
  if (!on) return null
  const connection = on.connection_name ?? 'its connection'
  // Held: the connection is paused or disabled, and nothing runs through it (#484).
  if (on.reason === 'paused' || on.reason === 'disabled') return `Waiting: ${connection} is ${on.reason}`
  if (on.limit == null) return null
  return `Waiting: ${connection} runs at most ${on.limit.toLocaleString('en-US')} at once`
}

// A run's status as it is shown: a queued run a paused or disabled connection holds shows as that,
// not as Queued, which would read as waiting for a worker. What is stored stays QUEUED.
export function shownStatus(run: Pick<Run, 'status' | 'waiting_on'>): string {
  const reason = run.waiting_on?.reason
  if (run.status === 'QUEUED' && (reason === 'paused' || reason === 'disabled')) return reason.toUpperCase()
  return run.status
}

export function shownStatusClass(run: Pick<Run, 'status' | 'waiting_on'>): string {
  const shown = shownStatus(run)
  return shown === run.status ? statusClass(run.status) : pipelineStatusClass(shown)
}

export function retryLine(run: Run): string | null {
  if (run.status === 'CONFIG_ERROR')
    return "Terminal — fix the pipeline configuration; this run won't be retried."
  if (run.status !== 'FAILED') return null
  const count =
    run.max_attempts == null ? `Attempt ${run.attempt}` : `Attempt ${run.attempt} of ${run.max_attempts}`
  switch (run.retry) {
    case 'exhausted':
      return `${count} · retries exhausted`
    case 'retried':
      return run.next_attempt_at
        ? `${count} · next attempt ${shortWhen(run.next_attempt_at)}`
        : `${count} · retried as attempt ${run.attempt + 1}`
    case 'pending':
      return `${count} · will be retried shortly`
    case 'superseded':
      return `${count} · not retried — a later run replaced it`
    case 'inactive':
      return `${count} · not retried while the pipeline is paused or disabled`
    case 'held':
      // Its connection is paused or disabled (#484): the retry is queued once it is back.
      return `${count} · retried once its connection is active again`
    default:
      return count
  }
}

export function formatBetween(startIso: string | null, endIso: string | null): string {
  if (!startIso || !endIso) return '—'
  const ms = new Date(endIso).getTime() - new Date(startIso).getTime()
  if (!Number.isFinite(ms) || ms < 0) return '—'
  if (ms < 1000) return '<1s'
  const s = Math.round(ms / 1000)
  if (s < 60) return `${s}s`
  if (s < 3600) return `${Math.floor(s / 60)}m ${s % 60}s`
  // From an hour up the seconds say nothing: a three-hour run read "183m 12s".
  return `${Math.floor(s / 3600)}h ${Math.floor((s % 3600) / 60)}m`
}

export function formatDuration(run: Run): string {
  if (!run.started_at) return '—'
  return formatBetween(run.started_at, run.completed_at ?? new Date().toISOString())
}

// Pipeline status (distinct from run status): PAUSED is a deliberate state, so it
// reads warn-orange rather than the muted gray used for inert states.
export function pipelineStatusClass(status: string): string {
  const u = status.toUpperCase()
  if (u === 'ACTIVE' || u === 'ENABLED') return 'pill ok'
  if (u.includes('ERROR') || u === 'FAILED') return 'pill fail'
  if (u === 'PAUSED') return 'pill paused'
  if (u === 'DISABLED') return 'pill disabled'
  return 'pill canceled'
}
