import type { Run } from '../api/client'
import type { Series } from './runCharts'

// How fast a pipeline's successful runs move rows, and whether the latest ones are slower than
// its trend (shown as Trend; a run well under it is an Anomaly). A run's rate is the rows it read over the time it worked (started to
// completed: reading, staging and the merge, never the wait in the queue). A run is compared only
// with the same pipeline's own earlier runs.

// The runs before a run that make its "typical": their median, so one odd run moves nothing.
export const BASELINE_RUNS = 20
// Fewer measured runs than this before a run and it has no typical yet.
export const MIN_BASELINE = 5
// A run shorter than this is mostly connecting and preparing, whatever its rows: not rated. Nor is
// a run that read no rows, however long it worked: it has no rate, and a zero would drag the trend.
export const MIN_SECONDS = 5
// An anomaly: under this share of the trend.
export const SLOW_BELOW = 0.6

export type Stage = 'extract' | 'read' | 'stage' | 'merge'

export interface Rated {
  id: string
  at: string
  rows: number
  seconds: number | null
  // Rows a second; null for a run too short to rate.
  rate: number | null
  // The median rate of the measured runs before this one; null until there are enough.
  typical: number | null
  // How many runs that median is of.
  baseline: number
  slow: boolean
  stages: Partial<Record<Stage, number>>
}

function seconds(from: string | null, to: string | null): number | null {
  if (!from || !to) return null
  const ms = new Date(to).getTime() - new Date(from).getTime()
  return Number.isFinite(ms) && ms >= 0 ? ms / 1000 : null
}

function median(values: number[]): number {
  const sorted = [...values].sort((a, b) => a - b)
  const mid = sorted.length >> 1
  return sorted.length % 2 ? sorted[mid] : (sorted[mid - 1] + sorted[mid]) / 2
}

function stagesOf(r: Run): Partial<Record<Stage, number>> {
  const merge = seconds(r.staged_at, r.completed_at)
  const out: Partial<Record<Stage, number>> = {}
  if (r.read_seconds != null && r.stage_seconds != null) {
    out.read = r.read_seconds
    out.stage = r.stage_seconds
  } else {
    const extract = seconds(r.started_at, r.staged_at)
    if (extract !== null) out.extract = extract
  }
  if (merge !== null) out.merge = merge
  return out
}

// The runs a chart shows with the rated runs asked for apart (the API's `min_rows` and
// `min_seconds`, which are MIN_SECONDS and a row here), newest first as the API lists both. On a
// pipeline whose runs mostly read nothing, the runs shown hold too few rated ones for a trend; the
// rated ones reach back as far as it takes. The two are asked for apart, so the
// rated ones may hold a run that finished after the runs shown were asked for: a chart picks its
// runs out of the answer by id, never by count.
export function withRated(shown: Run[], ratedRuns: Run[]): Run[] {
  const ids = new Set(shown.map((r) => r.id))
  const queued = (r: Run) => r.queued_at ?? ''
  return [...shown, ...ratedRuns.filter((r) => !ids.has(r.id))].sort(
    (a, b) => queued(b).localeCompare(queued(a)) || b.id.localeCompare(a.id),
  )
}

// Successful runs as the API lists them, newest first; answered oldest first, as a chart reads.
export function rated(runs: Run[]): Rated[] {
  const out: Rated[] = []
  const before: number[] = []
  for (const r of [...runs].reverse()) {
    const worked = seconds(r.started_at, r.completed_at)
    const rate =
      worked !== null && worked >= MIN_SECONDS && r.records_extracted > 0
        ? r.records_extracted / worked
        : null
    const window = before.slice(-BASELINE_RUNS)
    const typical = window.length >= MIN_BASELINE ? median(window) : null
    out.push({
      id: r.id,
      at: r.started_at ?? r.queued_at ?? '',
      rows: r.records_extracted,
      seconds: worked,
      rate,
      typical,
      baseline: window.length,
      slow: rate !== null && typical !== null && rate < typical * SLOW_BELOW,
      stages: stagesOf(r),
    })
    if (rate !== null) before.push(rate)
  }
  return out
}

export interface Slowdown {
  rate: number
  typical: number
  // How far under typical, as a whole percentage.
  below: number
  // How many of the latest measured runs in a row were slow, this one included.
  streak: number
  // The stage most of the extra time went to; null when no one stage explains it.
  stage: Stage | null
}

// Whether the pipeline is slower than usual now: its latest measured run, and where the time went.
export function slowdown(points: Rated[]): Slowdown | null {
  const measured = points.filter((p) => p.rate !== null)
  const last = measured.at(-1)
  if (!last || !last.slow || last.rate === null || last.typical === null) return null
  let streak = 0
  for (let i = measured.length - 1; i >= 0 && measured[i].slow; i--) streak++
  // Each stage's usual cost a row, from the runs before the slow ones; the stage whose time grew
  // the most past that, if it is most of the growth. No stage is named unless every one of the
  // run's stages has earlier runs to compare with: the first run to record Read and Staging apart
  // follows runs that have only Extract, and the merge alone would take the blame.
  const usual = measured.slice(0, measured.length - streak).slice(-BASELINE_RUNS)
  let stage: Stage | null = null
  let most = 0
  let total = 0
  let comparable = true
  for (const key of Object.keys(last.stages) as Stage[]) {
    const perRow = usual
      .filter((p) => p.stages[key] !== undefined)
      .map((p) => (p.stages[key] as number) / p.rows)
    if (perRow.length === 0) {
      comparable = false
      break
    }
    const extra = Math.max(0, (last.stages[key] as number) - median(perRow) * last.rows)
    total += extra
    if (extra > most) {
      most = extra
      stage = key
    }
  }
  return {
    rate: last.rate,
    typical: last.typical,
    below: Math.round((1 - last.rate / last.typical) * 100),
    streak,
    stage: comparable && total > 0 && most / total >= 0.6 ? stage : null,
  }
}

const STAGE_WORDS: Record<Stage, string> = {
  extract: 'reading the source and staging',
  read: 'reading the source',
  stage: 'staging',
  merge: 'the merge',
}

export const rateText = (rate: number | null) =>
  rate === null ? '—' : Math.round(rate).toLocaleString('en-US')

export function slowdownText(s: Slowdown): string {
  const lead =
    s.streak > 1
      ? `The last ${s.streak} successful runs were anomalies. The latest`
      : 'The last successful run'
  const where = s.stage ? ` Most of the extra time went to ${STAGE_WORDS[s.stage]}.` : ''
  return `${lead} moved ${rateText(s.rate)} rows per second, ${s.below}% below this pipeline's trend of ${rateText(s.typical)}.${where}`
}

const UNRATED = `read no rows or worked under ${MIN_SECONDS} seconds`

// Under the chart: the latest figures in words, or why there are none. Of the runs the chart
// shows, never of the earlier ones read only for their trend: each run carries its own baseline.
export function throughputNote(points: Rated[]): string {
  const measured = points.filter((p) => p.rate !== null)
  const last = measured.at(-1)
  if (!last) return `Every run here ${UNRATED}: such a run is not rated.`
  const latest = `Latest: ${rateText(last.rate)} rows per second.`
  const typical =
    last.typical === null
      ? ` Trend shows once ${MIN_BASELINE} runs have been rated.`
      : ` Trend: ${rateText(last.typical)}, the median of the ${last.baseline} rated runs before it.`
  const unrated = points.length - measured.length
  const skipped =
    unrated > 0
      ? ` ${unrated} ${unrated === 1 ? 'run that' : 'runs that'} ${UNRATED} ${unrated === 1 ? 'is' : 'are'} not rated.`
      : ''
  return latest + typical + skipped
}

export type RateKey = 'rate' | 'typical' | 'slow'

export const RATE_SERIES: Series<RateKey>[] = [
  { key: 'rate', label: 'Rows per second', color: 'var(--chart-1)' },
  { key: 'typical', label: 'Trend', color: 'var(--chart-3)', dashed: true },
  { key: 'slow', label: 'Anomaly', color: 'var(--warn)', diamond: true },
]

export function comparedText(p: Rated): string {
  if (p.rate === null) return 'Not rated'
  if (p.typical === null) return '—'
  const change = Math.round((p.rate / p.typical - 1) * 100)
  const words = change === 0 ? 'On trend' : `${Math.abs(change)}% ${change > 0 ? 'faster' : 'slower'}`
  return p.slow ? `${words} (anomaly)` : words
}
