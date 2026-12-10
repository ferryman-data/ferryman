import type { ReactNode } from 'react'
import {
  Bar,
  BarChart,
  CartesianGrid,
  Line,
  LineChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts'
import type { QueueWaitHour, Run, RunCounts } from '../api/client'
import { countedRuns, OUTCOME_SERIES, outcomePoints, RUN_WINDOWS, windowWords } from '../lib/runCounts'
import {
  axisDuration,
  axisTime,
  compact,
  durationText,
  lacksChangeCounts,
  QUEUE_SERIES,
  queuePoints,
  ROW_SERIES,
  rowPoints,
  SPLIT_TIMING_SERIES,
  TIMING_SERIES,
  timingPoints,
  timingSeries,
  timingShares,
  type Series,
} from '../lib/runCharts'
import { shortWhen } from '../lib/runs'
import { comparedText, RATE_SERIES, rated, rateText, throughputNote, type Rated } from '../lib/throughput'

const HEIGHT = 220
// A chart draws again for a new width at most this often (Recharts' `debounce` is a throttle).
// Longer than the sidebar's fold (--dur-slide-in, index.css), so a fold is one redraw after it
// ends: redrawn on every frame of it, the two charts on a pipeline's page held the main thread for
// most of the slide, and it stuttered. Until then a chart keeps its old width, cut or short.
const RESIZE_THROTTLE_MS = 300
const AXIS_TICK = { fill: 'var(--muted)', fontSize: 11 }
// The right margin leaves room for the last tick's label, which centers on the last point.
const MARGIN = { top: 8, right: 24, bottom: 0, left: 0 }

type Point = { id: string; at: string } & Record<string, number | string | null>

const swatchClass = (s: Series<string>) =>
  s.diamond ? 'swatch diamond' : s.dashed ? 'swatch dashed' : s.square ? 'swatch square' : 'swatch'

function Legend<K extends string>({ series }: { series: Series<K>[] }) {
  return (
    <ul className="chart-legend">
      {series.map((s) => (
        <li key={s.key}>
          <span className={swatchClass(s)} style={{ background: s.color }} aria-hidden="true" />
          {s.label}
        </li>
      ))}
    </ul>
  )
}

// Recharts hands the hovered point's row to the tooltip as payload[0].payload.
function ChartTooltip<K extends string>({
  active,
  payload,
  series,
  format,
  stacked = false,
}: {
  active?: boolean
  payload?: ReadonlyArray<{ payload?: Point }>
  series: Series<K>[]
  format: (v: number | null) => string
  stacked?: boolean
}) {
  const point = payload?.[0]?.payload
  if (!active || !point) return null
  return (
    <div className="chart-tooltip">
      <div className="when">{shortWhen(point.at)}</div>
      {/* A stack lists top segment first, as it is drawn; lines follow the legend. */}
      {(stacked ? [...series].reverse() : series).map((s) => (
        <div key={s.key} className="row">
          <span
            className={s.square ? 'swatch square' : 'swatch'}
            style={{ background: s.color }}
            aria-hidden="true"
          />
          <span className="name">{s.label}</span>
          <span className="value">{format(point[s.key] as number | null)}</span>
        </div>
      ))}
    </div>
  )
}

function ChartCard<K extends string>({
  title,
  description,
  series,
  points,
  format,
  note,
  columns,
  rowHead = 'Run started',
  children,
}: {
  title: string
  description: string
  series: Series<K>[]
  points: Point[]
  format: (v: number | null) => string
  note?: ReactNode
  // The table's columns when they are not the series: each a heading and a point's words.
  columns?: { label: string; text: (p: Point) => string }[]
  // What the table's first column holds, when a point is not a run.
  rowHead?: string
  children: ReactNode
}) {
  const cols =
    columns ?? series.map((s) => ({ label: s.label, text: (p: Point) => format(p[s.key] as number | null) }))
  return (
    <section className="card chart-card">
      <div className="chart-head">
        <h2 className="chart-title">{title}</h2>
        <Legend series={series} />
      </div>
      <div className="chart-plot" role="img" aria-label={description}>
        {children}
      </div>
      {note && <p className="chart-note">{note}</p>}
      {/* Three of the light theme's series colors are below 3:1 on white: the table carries
          every value for anyone who can't tell them apart. */}
      <details className="chart-table">
        <summary>View as table</summary>
        <div className="table-scroll">
          <table className="grid">
            <thead>
              <tr>
                <th className="grow">{rowHead}</th>
                {cols.map((c) => (
                  <th key={c.label} className="num">
                    {c.label}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {[...points].reverse().map((p) => (
                <tr key={p.id}>
                  <td className="grow when">{shortWhen(p.at)}</td>
                  {cols.map((c) => (
                    <td key={c.label} className="num" data-label={c.label}>
                      {c.text(p)}
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </details>
    </section>
  )
}

const countText = (v: number | null) => (v === null ? '—' : v.toLocaleString('en-US'))

type DotProps = { cx?: number; cy?: number; index?: number }

// A square series draws its own marker, sized to cover the same area as the circle (r * 1.8 a side).
function marker<K extends string>(s: Series<K>, r: number) {
  const ring = { fill: s.color, stroke: 'var(--surface)', strokeWidth: 2 }
  if (!s.square) return { r, ...ring }
  const side = r * 1.8
  return ({ cx, cy, index }: DotProps) =>
    cx == null || cy == null ? (
      <g key={index} />
    ) : (
      <rect key={index} x={cx - side / 2} y={cy - side / 2} width={side} height={side} {...ring} />
    )
}

export function RowsChart({ runs }: { runs: Run[] }) {
  const points = rowPoints(runs)
  return (
    <ChartCard
      title="Rows per run"
      description={`Rows read, inserted, updated and deleted by the last ${points.length} successful runs.`}
      series={ROW_SERIES}
      points={points}
      format={countText}
      note={
        lacksChangeCounts(points)
          ? 'Older runs have no inserted, updated or deleted counts: they were recorded from a later release.'
          : undefined
      }
    >
      <ResponsiveContainer width="100%" height={HEIGHT} debounce={RESIZE_THROTTLE_MS}>
        <LineChart data={points} margin={MARGIN}>
          <CartesianGrid vertical={false} stroke="var(--border)" />
          <XAxis
            dataKey="at"
            tickFormatter={axisTime(points)}
            tick={AXIS_TICK}
            tickLine={false}
            axisLine={{ stroke: 'var(--border-strong)' }}
            minTickGap={32}
          />
          <YAxis
            tickFormatter={compact}
            tick={AXIS_TICK}
            tickLine={false}
            axisLine={false}
            width={44}
            allowDecimals={false}
          />
          <Tooltip
            cursor={{ stroke: 'var(--border-strong)' }}
            content={(props) => <ChartTooltip {...props} series={ROW_SERIES} format={countText} />}
          />
          {ROW_SERIES.map((s) => (
            <Line
              key={s.key}
              type="linear"
              dataKey={s.key}
              name={s.label}
              stroke={s.color}
              strokeWidth={2}
              dot={marker(s, 4)}
              activeDot={marker(s, 5)}
              isAnimationActive={false}
            />
          ))}
        </LineChart>
      </ResponsiveContainer>
    </ChartCard>
  )
}

// Where a run's time goes on average, over the runs charted: one bar the width of the page, cut
// into each stage's share. Its legend carries every figure, so it has no table of its own.
export function TimeShareCard({ runs }: { runs: Run[] }) {
  const shares = timingShares(timingPoints(runs), timingSeries(runs))
  if (shares.length === 0) return null
  return (
    <section className="card chart-card share-card">
      <h2 className="chart-title">Average share of a run's time</h2>
      <div
        className="share-bar"
        role="img"
        aria-label={`On average: ${shares.map((s) => `${s.label} ${Math.round(s.share)}%`).join(', ')}.`}
      >
        <div className="share-fill">
          <div className="share-run">
            {shares.map((s) => (
              <span key={s.key} style={{ width: `${s.share}%`, background: s.color }} />
            ))}
          </div>
        </div>
      </div>
      <ul className="chart-legend" aria-hidden="true">
        {shares.map((s) => (
          <li key={s.key}>
            <span className={swatchClass(s)} style={{ background: s.color }} />
            {s.label} <span className="share-value">{Math.round(s.share)}%</span>
          </li>
        ))}
      </ul>
    </section>
  )
}

export function TimingChart({ runs }: { runs: Run[] }) {
  const points = timingPoints(runs)
  const series = timingSeries(runs)
  const last = series.length - 1
  return (
    <ChartCard
      title="Timing"
      description={
        series === SPLIT_TIMING_SERIES
          ? `Time each of the last ${points.length} successful runs spent queued, reading, staging and merging.`
          : series === TIMING_SERIES
            ? `Time each of the last ${points.length} successful runs spent queued, extracting and merging.`
            : `Time each of the last ${points.length} successful runs spent queued, reading, staging and merging. Extract is both reading and staging, for a run that did not record them apart.`
      }
      series={series}
      points={points}
      format={durationText}
    >
      <ResponsiveContainer width="100%" height={HEIGHT} debounce={RESIZE_THROTTLE_MS}>
        <BarChart data={points} margin={MARGIN} barCategoryGap="20%">
          <CartesianGrid vertical={false} stroke="var(--border)" />
          <XAxis
            dataKey="at"
            tickFormatter={axisTime(points)}
            tick={AXIS_TICK}
            tickLine={false}
            axisLine={{ stroke: 'var(--border-strong)' }}
            minTickGap={32}
          />
          <YAxis tickFormatter={axisDuration} tick={AXIS_TICK} tickLine={false} axisLine={false} width={52} />
          <Tooltip
            cursor={{ fill: 'var(--highlight)' }}
            content={(props) => <ChartTooltip {...props} series={series} format={durationText} stacked />}
          />
          {/* The surface-colored stroke is the 2px gap between stacked segments; only the top
              segment rounds its end. */}
          {series.map((s, i) => (
            <Bar
              key={s.key}
              dataKey={s.key}
              name={s.label}
              stackId="time"
              fill={s.color}
              stroke="var(--surface)"
              strokeWidth={2}
              maxBarSize={24}
              radius={i === last ? [4, 4, 0, 0] : 0}
              isAnimationActive={false}
            />
          ))}
        </BarChart>
      </ResponsiveContainer>
    </ChartCard>
  )
}

type Runs = Map<string, Rated>

function RateTooltip({
  active,
  payload,
  runs,
}: {
  active?: boolean
  payload?: ReadonlyArray<{ payload?: Point }>
  runs: Runs
}) {
  const point = payload?.[0]?.payload
  const run = point && runs.get(point.id)
  if (!active || !point || !run) return null
  return (
    <div className="chart-tooltip">
      <div className="when">{shortWhen(point.at)}</div>
      {RATE_SERIES.filter((s) => s.key !== 'slow').map((s) => (
        <div key={s.key} className="row">
          <span className={swatchClass(s)} style={{ background: s.color }} aria-hidden="true" />
          <span className="name">{s.label}</span>
          <span className="value">{rateText(s.key === 'rate' ? run.rate : run.typical)}</span>
        </div>
      ))}
      <div className="row">
        <span className="name">
          {run.rows.toLocaleString('en-US')} rows in {durationText(run.seconds)}
        </span>
      </div>
      {run.typical !== null && (
        <div className="row">
          {run.slow && (
            <span className="swatch diamond" style={{ background: 'var(--warn)' }} aria-hidden="true" />
          )}
          <span className="name">{comparedText(run)}</span>
        </div>
      )}
    </div>
  )
}

// A slow run's marker: a diamond over the line's own dot, so it is told by shape as well as color.
function rateDot(r: number, runs: Runs) {
  const line = RATE_SERIES[0]
  return ({ cx, cy, index, payload }: DotProps & { payload?: Point }) => {
    const run = payload && runs.get(payload.id)
    if (cx == null || cy == null || run?.rate == null) return <g key={index} />
    if (!run.slow)
      return (
        <circle key={index} cx={cx} cy={cy} r={r} fill={line.color} stroke="var(--surface)" strokeWidth={2} />
      )
    const d = r * 1.8
    return (
      <path
        key={index}
        d={`M${cx} ${cy - d}L${cx + d} ${cy}L${cx} ${cy + d}L${cx - d} ${cy}Z`}
        fill="var(--warn)"
        stroke="var(--surface)"
        strokeWidth={2}
      />
    )
  }
}

// `history` reaches further back than the runs charted, so the oldest run charted has runs before
// it to be compared with. The points are the runs charted, by id: `history` may hold a newer run
// that finished after `runs` was asked for.
export function ThroughputChart({ runs, history }: { runs: Run[]; history: Run[] }) {
  const charted = new Set(runs.map((r) => r.id))
  const shown = rated(history).filter((p) => charted.has(p.id))
  const byId: Runs = new Map(shown.map((p) => [p.id, p]))
  const of = (p: Point) => byId.get(p.id) as Rated
  const points: Point[] = shown.map((p) => ({
    id: p.id,
    at: p.at,
    rate: p.rate === null ? null : Math.round(p.rate),
    typical: p.typical === null ? null : Math.round(p.typical),
  }))
  const anyRated = shown.some((p) => p.rate !== null)
  const anySlow = shown.some((p) => p.slow)
  const series = RATE_SERIES.filter((s) => s.key !== 'slow' || anySlow)
  return (
    <ChartCard
      title="Throughput"
      description={`Rows per second moved by the last ${points.length} successful runs, against the pipeline's trend.`}
      series={series}
      points={points}
      format={rateText}
      note={throughputNote(shown)}
      columns={[
        { label: 'Rows', text: (p) => of(p).rows.toLocaleString('en-US') },
        { label: 'Worked for', text: (p) => durationText(of(p).seconds) },
        { label: 'Rows per second', text: (p) => rateText(of(p).rate) },
        { label: 'Trend', text: (p) => rateText(of(p).typical) },
        { label: 'Compared', text: (p) => comparedText(of(p)) },
      ]}
    >
      {anyRated ? (
        <ResponsiveContainer width="100%" height={HEIGHT} debounce={RESIZE_THROTTLE_MS}>
          <LineChart data={points} margin={MARGIN}>
            <CartesianGrid vertical={false} stroke="var(--border)" />
            <XAxis
              dataKey="at"
              tickFormatter={axisTime(points)}
              tick={AXIS_TICK}
              tickLine={false}
              axisLine={{ stroke: 'var(--border-strong)' }}
              minTickGap={32}
            />
            <YAxis
              tickFormatter={compact}
              tick={AXIS_TICK}
              tickLine={false}
              axisLine={false}
              width={44}
              allowDecimals={false}
              domain={[0, 'auto']}
            />
            <Tooltip
              cursor={{ stroke: 'var(--border-strong)' }}
              content={(props) => <RateTooltip {...props} runs={byId} />}
            />
            <Line
              type="stepAfter"
              dataKey="typical"
              name="Trend"
              stroke={RATE_SERIES[1].color}
              strokeWidth={2}
              strokeDasharray="6 5"
              dot={false}
              activeDot={false}
              connectNulls
              isAnimationActive={false}
            />
            <Line
              type="linear"
              dataKey="rate"
              name="Rows per second"
              stroke={RATE_SERIES[0].color}
              strokeWidth={2}
              dot={rateDot(4, byId)}
              activeDot={rateDot(5, byId)}
              connectNulls
              isAnimationActive={false}
            />
          </LineChart>
        </ResponsiveContainer>
      ) : (
        <p className="chart-empty">No rated run yet</p>
      )}
    </ChartCard>
  )
}

// How long runs waited for a worker, hour by hour: the Processes page's sign of too few workers.
export function QueueWaitChart({ hours }: { hours: QueueWaitHour[] }) {
  const points: Point[] = queuePoints(hours)
  const runs = new Map(hours.map((h) => [h.at, h.runs]))
  return (
    <ChartCard
      title="Queue wait"
      description="How long pipeline runs waited for a worker to start them, for each of the last 24 hours."
      series={QUEUE_SERIES}
      points={points}
      format={durationText}
      note="How long pipeline runs waited for a worker, by the hour they started. A wait that keeps growing means the workers are not keeping up. Time a run was held back by a paused connection or a connection's limit counts too."
      columns={[
        { label: 'Runs started', text: (p) => (runs.get(p.id) ?? 0).toLocaleString('en-US') },
        ...QUEUE_SERIES.map((s) => ({
          label: s.label,
          text: (p: Point) => durationText(p[s.key] as number | null),
        })),
      ]}
    >
      <ResponsiveContainer width="100%" height={HEIGHT} debounce={RESIZE_THROTTLE_MS}>
        <LineChart data={points} margin={MARGIN}>
          <CartesianGrid vertical={false} stroke="var(--border)" />
          <XAxis
            dataKey="at"
            tickFormatter={axisTime(points)}
            tick={AXIS_TICK}
            tickLine={false}
            axisLine={{ stroke: 'var(--border-strong)' }}
            minTickGap={32}
          />
          <YAxis tickFormatter={axisDuration} tick={AXIS_TICK} tickLine={false} axisLine={false} width={52} />
          <Tooltip
            cursor={{ stroke: 'var(--border-strong)' }}
            content={(props) => <ChartTooltip {...props} series={QUEUE_SERIES} format={durationText} />}
          />
          {QUEUE_SERIES.map((s) => (
            <Line
              key={s.key}
              type="linear"
              dataKey={s.key}
              name={s.label}
              stroke={s.color}
              strokeWidth={2}
              dot={marker(s, 3)}
              activeDot={marker(s, 5)}
              connectNulls
              isAnimationActive={false}
            />
          ))}
        </LineChart>
      </ResponsiveContainer>
    </ChartCard>
  )
}

// How many runs were queued in each step of the Overview's window, and what became of them.
export function RunCountsChart({ counts }: { counts: RunCounts }) {
  const points: Point[] = outcomePoints(counts)
  const last = OUTCOME_SERIES.length - 1
  const bar = RUN_WINDOWS.find((w) => w.value === counts.window)?.bar ?? ''
  const words = windowWords(counts.window)
  return (
    <ChartCard
      title="Runs"
      description={`Runs queued in ${words}, in bars of ${bar}: how many succeeded, failed, were canceled or are still in flight.`}
      series={OUTCOME_SERIES}
      points={points}
      format={countText}
      rowHead="From"
      note={
        countedRuns(counts) === 0
          ? `No run was queued in ${words}.`
          : `Each bar is ${bar === 'hour' ? 'an hour' : bar}, and holds the runs queued in it.`
      }
    >
      <ResponsiveContainer width="100%" height={HEIGHT} debounce={RESIZE_THROTTLE_MS}>
        <BarChart data={points} margin={MARGIN} barCategoryGap="20%">
          <CartesianGrid vertical={false} stroke="var(--border)" />
          <XAxis
            dataKey="at"
            tickFormatter={axisTime(points)}
            tick={AXIS_TICK}
            tickLine={false}
            axisLine={{ stroke: 'var(--border-strong)' }}
            minTickGap={32}
          />
          <YAxis
            tickFormatter={compact}
            tick={AXIS_TICK}
            tickLine={false}
            axisLine={false}
            width={44}
            allowDecimals={false}
          />
          <Tooltip
            cursor={{ fill: 'var(--highlight)' }}
            content={(props) => (
              <ChartTooltip {...props} series={OUTCOME_SERIES} format={countText} stacked />
            )}
          />
          {OUTCOME_SERIES.map((s, i) => (
            <Bar
              key={s.key}
              dataKey={s.key}
              name={s.label}
              stackId="runs"
              fill={s.color}
              stroke="var(--surface)"
              strokeWidth={2}
              maxBarSize={24}
              radius={i === last ? [4, 4, 0, 0] : 0}
              isAnimationActive={false}
            />
          ))}
        </BarChart>
      </ResponsiveContainer>
    </ChartCard>
  )
}

// The page loads this on demand (React.lazy): Recharts is most of its weight and no other page
// draws a chart.
export default function RunCharts({ runs, history }: { runs: Run[]; history: Run[] }) {
  return (
    <>
      <TimeShareCard runs={runs} />
      <div className="chart-grid">
        <ThroughputChart runs={runs} history={history} />
        <TimingChart runs={runs} />
        <RowsChart runs={runs} />
      </div>
    </>
  )
}
