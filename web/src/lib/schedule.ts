import type { NextRun } from '../api/client'

export const INTERVAL_PRESETS = [
  { label: '15m', seconds: 900 },
  { label: '30m', seconds: 1800 },
  { label: '1h', seconds: 3600 },
  { label: '6h', seconds: 21600 },
  { label: '24h', seconds: 86400 },
]

// How stale the data is allowed to get before the next run is due.
export const SLA_PRESETS = [
  { label: '1h', seconds: 3600 },
  { label: '4h', seconds: 14400 },
  { label: '12h', seconds: 43200 },
  { label: '24h', seconds: 86400 },
]

// Floor between runs, so a fast-running pipeline doesn't run continuously.
export const MIN_INTERVAL_PRESETS = [
  { label: '1m', seconds: 60 },
  { label: '5m', seconds: 300 },
  { label: '15m', seconds: 900 },
  { label: '1h', seconds: 3600 },
]

// How long a run may take before it is stopped; "Default" (no override) is offered beside them.
export const RUN_TIMEOUT_PRESETS = [
  { label: '1h', seconds: 3600 },
  { label: '6h', seconds: 21600 },
  { label: '12h', seconds: 43200 },
  { label: '2d', seconds: 172800 },
]

// api/schemas.py:RunTimeout's bounds are 60 s (toSeconds' floor) to 30 days.
export const MAX_RUN_TIMEOUT_SECONDS = 30 * 86400

export interface ScheduleValues {
  intervalSeconds: number
  slaSeconds: number
  minIntervalSeconds: number
}

// Keys must match scheduler/evaluator.py: interval_seconds for FIXED_INTERVAL,
// sla_seconds + min_interval_seconds for SLA_DRIVEN.
export function buildScheduleConfig(scheduleType: string, v: ScheduleValues): Record<string, number> | null {
  if (scheduleType === 'FIXED_INTERVAL') return { interval_seconds: v.intervalSeconds }
  if (scheduleType === 'SLA_DRIVEN')
    return { sla_seconds: v.slaSeconds, min_interval_seconds: v.minIntervalSeconds }
  return null
}

// At least a minute by default: the schedules' floor (api/pipelines.py:MIN_INTERVAL_SECONDS) and the
// time limit's. A retry's delay takes 1.
export function toSeconds(value: number, unit: 'minutes' | 'hours', minSeconds = 60): number {
  return Math.max(minSeconds, Math.round(value * (unit === 'minutes' ? 60 : 3600)))
}

export function suggestName(stream: string, destName: string): string {
  return stream && destName ? `${stream} → ${destName}` : ''
}

export function formatSeconds(total: number): string {
  if (total >= 172800 && total % 86400 === 0) return `${total / 86400}d`
  if (total % 3600 === 0) return `${total / 3600}h`
  if (total > 3600 && total % 60 === 0) return `${Math.floor(total / 3600)}h ${(total % 3600) / 60}m`
  if (total % 60 === 0) return `${total / 60}m`
  return `${total}s`
}

export function runTimeoutText(seconds: number | null | undefined, defaultSeconds: number): string {
  return seconds ? formatSeconds(seconds) : `${formatSeconds(defaultSeconds)} (default)`
}

// A schedule type in words, as the lists and a pipeline's page already say it ("Manual",
// "SLA 1h"); the read, write and delete strategies keep their enum names, these don't.
const SCHEDULE_TYPE_NAMES: Record<string, string> = {
  SLA_DRIVEN: 'Freshness SLA',
  FIXED_INTERVAL: 'Fixed interval',
  MANUAL: 'Manual',
}
export const scheduleTypeName = (scheduleType: string): string =>
  SCHEDULE_TYPE_NAMES[scheduleType] ?? scheduleType

// Omitted keys fall back to scheduler/evaluator.py's defaults, as the scheduler does.
export function scheduleText(scheduleType: string, config: Record<string, unknown> | null): string {
  const n = (key: string, fallback: number) =>
    typeof config?.[key] === 'number' ? (config[key] as number) : fallback
  if (scheduleType === 'FIXED_INTERVAL') return `every ${formatSeconds(n('interval_seconds', 3600))}`
  if (scheduleType === 'SLA_DRIVEN') return `SLA ${formatSeconds(n('sla_seconds', 3600))}`
  if (scheduleType === 'MANUAL') return 'Manual'
  return scheduleType
}

// api/schemas.py:RowCap's bounds: a whole number from 1 to the largest 32-bit integer.
export const MAX_ROWS_PER_RUN = 2 ** 31 - 1

// Pipeline.max_retries and retry_delay_seconds: their defaults (db/models/pipeline.py), the bounds of
// api/schemas.py's MaxRetries and RetryDelay, and api/pipelines._check_retries' longest last wait.
export const DEFAULT_MAX_RETRIES = 3
export const DEFAULT_RETRY_DELAY_SECONDS = 60
export const MAX_RETRIES = 10
export const MAX_RETRY_DELAY_SECONDS = 3600
export const MAX_RETRY_WAIT_SECONDS = 86400

export const RETRY_DELAY_PRESETS = [
  { label: '1m', seconds: 60 },
  { label: '5m', seconds: 300 },
  { label: '15m', seconds: 900 },
  { label: '1h', seconds: 3600 },
]

// The wait before each retry: the first delay, doubled with each attempt (scheduler.evaluator).
export function retryWaits(retries: number, delaySeconds: number): number[] {
  return Array.from({ length: retries }, (_, i) => delaySeconds * 2 ** i)
}

function listText(items: string[]): string {
  return items.length < 2 ? items.join('') : `${items.slice(0, -1).join(', ')} and ${items[items.length - 1]}`
}

export function retryText(retries: number, delaySeconds: number): string {
  if (retries === 0) return 'Not retried'
  const waits = listText(retryWaits(retries, delaySeconds).map(formatSeconds))
  return `${retries} ${retries === 1 ? 'time' : 'times'}, after ${waits}`
}

// Why these retries can't be saved, as the server would refuse them; null when they can.
export function retryProblem(retries: number, delaySeconds: number): string | null {
  const last = retryWaits(retries, delaySeconds).at(-1)
  if (last === undefined || last <= MAX_RETRY_WAIT_SECONDS) return null
  return `The last retry would wait ${formatSeconds(last)}; a wait can be at most ${formatSeconds(MAX_RETRY_WAIT_SECONDS)}. Retry fewer times or sooner.`
}

export function rowCapText(rows: number | null | undefined): string {
  return rows ? rows.toLocaleString('en-US') : 'No cap'
}

export function nextRunText(next: NextRun, now: Date): string {
  const seconds = Math.round((new Date(next.at).getTime() - now.getTime()) / 1000)
  const prefix =
    next.kind === 'retry'
      ? `Retry, attempt ${next.attempt}, `
      : next.kind === 'continue'
        ? 'Next part of the backfill, '
        : ''
  if (seconds <= 0) return `${prefix}due now`
  let when: string
  if (seconds < 60) when = 'in under a minute'
  else if (seconds < 3600) when = `in ${Math.floor(seconds / 60)}m`
  else if (seconds < 86400) {
    const minutes = Math.floor((seconds % 3600) / 60)
    when = `in ${Math.floor(seconds / 3600)}h${minutes ? ` ${minutes}m` : ''}`
  } else when = `in ${Math.floor(seconds / 86400)}d`
  return `${prefix}${when}`
}
