import type { RunCounts, RunWindow } from '../api/client'
import type { Series } from './runCharts'

// The windows the Overview counts runs over, as the API takes them (`api/runs.RUN_WINDOWS`), each
// with the words that finish "in the last …" and the length of one of its bars.
export const RUN_WINDOWS: { value: RunWindow; label: string; last: string; bar: string }[] = [
  { value: '1h', label: '1 h', last: 'hour', bar: '5 minutes' },
  { value: '4h', label: '4 h', last: '4 hours', bar: '15 minutes' },
  { value: '24h', label: '24 h', last: '24 hours', bar: 'hour' },
]
export const DEFAULT_RUN_WINDOW: RunWindow = '4h'

// The window an address names, or the default: anything else typed or pasted there is none.
export const runWindow = (text: string): RunWindow =>
  RUN_WINDOWS.find((w) => w.value === text)?.value ?? DEFAULT_RUN_WINDOW

export const windowWords = (window: RunWindow): string =>
  `the last ${RUN_WINDOWS.find((w) => w.value === window)?.last ?? ''}`

export type OutcomeKey = 'succeeded' | 'failed' | 'canceled' | 'active'

// Stacked in this order from the baseline, each in its status's own color (a run's pill): the
// color is the status here, as a diagram's failing card is. The square swatch tells Failed from
// Succeeded without the color.
export const OUTCOME_SERIES: Series<OutcomeKey>[] = [
  { key: 'succeeded', label: 'Succeeded', color: 'var(--ok)' },
  { key: 'failed', label: 'Failed', color: 'var(--danger)', square: true },
  { key: 'canceled', label: 'Canceled', color: 'var(--muted)' },
  { key: 'active', label: 'In flight', color: 'var(--info)', square: true },
]

export function outcomePoints(counts: RunCounts) {
  return counts.buckets.map((b) => ({ id: b.at, ...b }))
}

// Every run counted in the window, whatever became of it.
export const countedRuns = (counts: RunCounts): number =>
  counts.succeeded + counts.failed + counts.canceled + counts.active
