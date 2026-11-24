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
import type { Run } from '../api/client'
import {
  axisDuration,
  axisTime,
  compact,
  durationText,
  lacksChangeCounts,
  ROW_SERIES,
  rowPoints,
  TIMING_SERIES,
  timingPoints,
  type Series,
} from '../lib/runCharts'
import { shortWhen } from '../lib/runs'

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

function Legend<K extends string>({ series }: { series: Series<K>[] }) {
  return (
    <ul className="chart-legend">
      {series.map((s) => (
        <li key={s.key}>
          <span
            className={s.square ? 'swatch square' : 'swatch'}
            style={{ background: s.color }}
            aria-hidden="true"
          />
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
  children,
}: {
  title: string
  description: string
  series: Series<K>[]
  points: Point[]
  format: (v: number | null) => string
  note?: ReactNode
  children: ReactNode
}) {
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
                <th className="grow">Run started</th>
                {series.map((s) => (
                  <th key={s.key} className="num">
                    {s.label}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {[...points].reverse().map((p) => (
                <tr key={p.id}>
                  <td className="grow when">{shortWhen(p.at)}</td>
                  {series.map((s) => (
                    <td key={s.key} className="num" data-label={s.label}>
                      {format(p[s.key] as number | null)}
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

export function TimingChart({ runs }: { runs: Run[] }) {
  const points = timingPoints(runs)
  const last = TIMING_SERIES.length - 1
  return (
    <ChartCard
      title="Run timing"
      description={`Time each of the last ${points.length} successful runs spent queued, extracting and merging.`}
      series={TIMING_SERIES}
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
            content={(props) => (
              <ChartTooltip {...props} series={TIMING_SERIES} format={durationText} stacked />
            )}
          />
          {/* The surface-colored stroke is the 2px gap between stacked segments; only the top
              segment rounds its end. */}
          {TIMING_SERIES.map((s, i) => (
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

// The page loads this on demand (React.lazy): Recharts is most of its weight and no other page
// draws a chart.
export default function RunCharts({ runs }: { runs: Run[] }) {
  return (
    <div className="chart-grid">
      <RowsChart runs={runs} />
      <TimingChart runs={runs} />
    </div>
  )
}
