import type { Run } from '../api/client'
import { VIEWER_CLOCK } from './clock'

export interface Series<K extends string> {
  key: K
  label: string
  color: string
  // Square markers and swatches: a second cue for a series whose color sits close to another's.
  square?: boolean
}

export type RowKey = 'read' | 'inserted' | 'updated' | 'deleted'
export type TimingKey = 'queue' | 'extract' | 'merge'

export const ROW_SERIES: Series<RowKey>[] = [
  { key: 'read', label: 'Read', color: 'var(--chart-1)' },
  { key: 'inserted', label: 'Inserted', color: 'var(--chart-2)' },
  { key: 'updated', label: 'Updated', color: 'var(--chart-3)', square: true },
  { key: 'deleted', label: 'Deleted', color: 'var(--chart-4)' },
]

// Stacked in this order from the baseline, which is the order a run passes through them.
export const TIMING_SERIES: Series<TimingKey>[] = [
  { key: 'queue', label: 'Queued', color: 'var(--chart-5)' },
  { key: 'extract', label: 'Extract', color: 'var(--chart-6)' },
  { key: 'merge', label: 'Merge', color: 'var(--chart-7)' },
]

export type RowPoint = { id: string; at: string } & Record<RowKey, number | null>
export type TimingPoint = { id: string; at: string } & Record<TimingKey, number | null>

// The API lists runs newest first; a chart reads left to right in time.
const oldestFirst = (runs: Run[]) => [...runs].reverse()

const when = (r: Run) => r.started_at ?? r.queued_at ?? ''

export function rowPoints(runs: Run[]): RowPoint[] {
  return oldestFirst(runs).map((r) => ({
    id: r.id,
    at: when(r),
    read: r.records_extracted,
    inserted: r.records_inserted,
    updated: r.records_updated,
    deleted: r.records_deleted,
  }))
}

function seconds(from: string | null, to: string | null): number | null {
  if (!from || !to) return null
  const ms = new Date(to).getTime() - new Date(from).getTime()
  return Number.isFinite(ms) && ms >= 0 ? ms / 1000 : null
}

export function timingPoints(runs: Run[]): TimingPoint[] {
  return oldestFirst(runs).map((r) => ({
    id: r.id,
    at: when(r),
    queue: seconds(r.queued_at, r.started_at),
    extract: seconds(r.started_at, r.staged_at),
    merge: seconds(r.staged_at, r.completed_at),
  }))
}

// Runs from before the change counts were recorded carry none; the chart says so rather than
// drawing them as zero.
export const lacksChangeCounts = (points: RowPoint[]) => points.some((p) => p.inserted === null)

const compactFormat = new Intl.NumberFormat('en-US', { notation: 'compact', maximumFractionDigits: 1 })

export const compact = (n: number) => compactFormat.format(n)

export function durationText(s: number | null): string {
  if (s === null) return '—'
  if (s < 1) return '<1s'
  const total = Math.round(s)
  if (total < 60) return `${total}s`
  const m = Math.floor(total / 60)
  if (m < 60) return `${m}m ${total % 60}s`
  return `${Math.floor(m / 60)}h ${m % 60}m`
}

const DAY_MS = 24 * 60 * 60 * 1000
const CLOSE_MS = 10 * 60 * 1000

// Made once, as compactFormat is: `toLocaleTimeString` with options builds a new format on every
// call (about 40 times slower), and Recharts formats every point's label on each draw.
const axisTimeFormat = new Intl.DateTimeFormat('en-US', {
  hour: 'numeric',
  minute: '2-digit',
  ...VIEWER_CLOCK,
})
// Runs minutes apart would all read "9:46": their seconds tell them apart.
const axisSecondFormat = new Intl.DateTimeFormat('en-US', {
  hour: 'numeric',
  minute: '2-digit',
  second: '2-digit',
  ...VIEWER_CLOCK,
})
const axisDateFormat = new Intl.DateTimeFormat('en-US', { month: 'short', day: 'numeric' })

// Runs that all fall within a day would all read "Oct 23"; their time of day tells them apart.
export function axisTime(points: { at: string }[]): (iso: string) => string {
  const times = points.map((p) => new Date(p.at).getTime()).filter(Number.isFinite)
  const span = times.length > 0 ? Math.max(...times) - Math.min(...times) : Infinity
  const format = span < CLOSE_MS ? axisSecondFormat : span < DAY_MS ? axisTimeFormat : axisDateFormat
  return (iso: string) => {
    // format() throws on an invalid date, where toLocaleTimeString said "Invalid Date".
    const d = new Date(iso)
    return Number.isNaN(d.getTime()) ? '' : format.format(d)
  }
}

// The axis starts at a real zero; "<1s" is for a measured run that was quick. Its ticks are evenly
// spaced, so under ten seconds they fall between whole seconds: each says its own value, where
// durationText would say "<1s" or one rounded second for several of them.
export function axisDuration(s: number): string {
  if (s === 0) return '0s'
  if (s < 1) return `${Math.round(s * 1000)}ms`
  if (s < 10 && !Number.isInteger(s)) return `${s.toFixed(1)}s`
  return durationText(s)
}
