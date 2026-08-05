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

export interface ScheduleValues {
  intervalSeconds: number
  slaSeconds: number
  minIntervalSeconds: number
}

// Keys must match scheduler/evaluator.py: interval_seconds for FIXED_INTERVAL,
// sla_seconds + min_interval_seconds for SLA_DRIVEN.
export function buildScheduleConfig(
  scheduleType: string,
  v: ScheduleValues,
): Record<string, number> | null {
  if (scheduleType === 'FIXED_INTERVAL') return { interval_seconds: v.intervalSeconds }
  if (scheduleType === 'SLA_DRIVEN')
    return { sla_seconds: v.slaSeconds, min_interval_seconds: v.minIntervalSeconds }
  return null
}

export function toSeconds(value: number, unit: 'minutes' | 'hours'): number {
  return Math.max(60, Math.round(value * (unit === 'minutes' ? 60 : 3600)))
}

export function suggestName(stream: string, destName: string): string {
  return stream && destName ? `${stream} → ${destName}` : ''
}
