import { lazy, useCallback, useEffect, useMemo, useState } from 'react'
import { useCan } from '../auth/permissions'
import { Link } from 'react-router-dom'
import {
  api,
  type Connection,
  type Job,
  type Pipeline,
  type Run,
  type RunCounts,
  type RunStats,
} from '../api/client'
import { ChartBoundary } from '../components/ErrorBoundary'
import MetricCell from '../components/MetricCell'
import Notice from '../components/Notice'
import Pagination from '../components/Pagination'
import RecordTotals from '../components/RecordTotals'
import RunsTable from '../components/RunsTable'
import Segmented from '../components/Segmented'
import { ChartCardSkeleton } from '../components/PipelineDetailSkeleton'
import { loadFailed } from '../lib/errors'
import { useErrorSlots } from '../lib/errorSlots'
import { useLatestRequest } from '../lib/latest'
import { useListParams } from '../lib/listParams'
import { DEFAULT_RUN_WINDOW, RUN_WINDOWS, runWindow, windowWords } from '../lib/runCounts'
import { isActive, shortWhen } from '../lib/runs'
import { usePolling } from '../lib/usePolling'
import ErrorText from '../components/ErrorText'
import RefreshButton from '../components/RefreshButton'

// Recharts is most of the chart's weight: loaded when the page draws it.
const RunCountsChart = lazy(() =>
  import('../components/RunCharts').then((m) => ({ default: m.RunCountsChart })),
)

export default function Overview() {
  const can = useCan()
  // Each section is fetched and shown only for what it needs (#138): the page has no guard of
  // its own, and a role may hold none of these. pipelines:view implies runs:view.
  const canRuns = can('runs:view')
  const canPipelines = can('pipelines:view')
  const canConnections = can('connections:view')
  // The window the cards, the chart and the list below all count, and the list's paging: in the
  // address, as a list's filters are.
  const url = useListParams()
  const { page, pageSize } = url
  const window = runWindow(url.get('window'))
  const [runs, setRuns] = useState<Run[] | null>(null)
  const [total, setTotal] = useState(0)
  const [counts, setCounts] = useState<RunCounts | null>(null)
  // Which window and page the figures and rows on screen answer: until they answer what is asked
  // now, they stay, and the list says it is being read again.
  const [answered, setAnswered] = useState('')
  const asking = [window, page, pageSize].join('|')
  const [fetchedPipelines, setPipelines] = useState<Pipeline[] | null>(null)
  const pipelines = useMemo(() => fetchedPipelines ?? [], [fetchedPipelines])
  const [connections, setConnections] = useState<Connection[] | null>(null)
  const canJobs = can('jobs:view')
  const [jobs, setJobs] = useState<Job[] | null>(null)
  const [stats, setStats] = useState<RunStats | null>(null)
  const [error, setErrorFor, errors] = useErrorSlots()
  const beginRunsRequest = useLatestRequest()
  const beginStatsRequest = useLatestRequest()
  const beginJobsRequest = useLatestRequest()

  const loadRuns = useCallback(() => {
    if (!canRuns) return Promise.resolve()
    // Latest wins, and a successful poll clears an earlier failure of its own.
    const isCurrent = beginRunsRequest()
    const counted = api.runCounts(window)
    const countsAnswered = counted
      .then((c) => {
        if (!isCurrent()) return
        setCounts(c)
        setErrorFor('counts', null)
      })
      .catch((e) => {
        if (isCurrent()) setErrorFor('counts', loadFailed('the run counts', e))
      })
    // The list is asked from where the counts say the window begins, so it holds the very runs
    // counted: two clocks would put a run in one and not the other.
    const runsAnswered = counted
      .then(
        (c) =>
          api
            .listRuns({ limit: pageSize, offset: (page - 1) * pageSize, queuedAfter: c.since })
            .then((p) => {
              if (!isCurrent()) return
              setRuns(p.items)
              setTotal(p.total)
              setErrorFor('runs', null)
            })
            .catch((e) => {
              if (isCurrent()) setErrorFor('runs', loadFailed('runs', e))
            }),
        // Said once, by the counts.
        () => {},
      )
      .finally(() => {
        if (isCurrent()) setAnswered(asking)
      })
    // Reloaded with the runs, so a run that finishes while the page polls moves the totals too.
    const statsCurrent = beginStatsRequest()
    const statsAnswered = api
      .runStats()
      .then((s) => {
        if (!statsCurrent()) return
        setStats(s)
        setErrorFor('stats', null)
      })
      .catch((e) => {
        if (statsCurrent()) setErrorFor('stats', loadFailed('the totals', e))
      })
    // Refresh is busy until all have answered.
    return Promise.all([countsAnswered, runsAnswered, statsAnswered])
  }, [canRuns, window, page, pageSize, asking, beginRunsRequest, beginStatsRequest, setErrorFor])

  // The jobs that need attention change as their runs do, so they are read again with the runs.
  const loadJobs = useCallback(() => {
    if (!canJobs) return Promise.resolve()
    const isCurrent = beginJobsRequest()
    return api
      .listJobs()
      .then((j) => {
        if (!isCurrent()) return
        setJobs(j)
        setErrorFor('jobs', null)
      })
      .catch((e) => {
        if (isCurrent()) setErrorFor('jobs', loadFailed('jobs', e))
      })
  }, [canJobs, beginJobsRequest, setErrorFor])
  const reload = useCallback(() => Promise.all([loadRuns(), loadJobs()]), [loadRuns, loadJobs])

  useEffect(() => {
    reload()
  }, [reload])

  // Asked once: another window or page of runs changes neither.
  useEffect(() => {
    if (canPipelines)
      api
        .listPipelines()
        .then(setPipelines)
        .catch((e) => setErrorFor('pipelines', loadFailed('pipelines', e)))
    if (canConnections)
      api
        .listConnections()
        .then(setConnections)
        .catch((e) => setErrorFor('connections', loadFailed('connections', e)))
  }, [canPipelines, canConnections, setErrorFor])

  // Follow a queued or running run, a job's too (one of SQL alone has no pipeline run), without
  // a reload; stops once none is in flight. The list is asked after the counts, so a run queued
  // between the two is in the list alone.
  usePolling(
    reload,
    (counts?.active ?? 0) > 0 ||
      (runs ?? []).some((r) => isActive(r.status)) ||
      (jobs ?? []).some((j) => j.last_run?.status === 'RUNNING'),
  )

  const attention = jobsNeedingAttention(jobs ?? [])
  const active = counts?.active ?? 0
  const refreshing = runs !== null && answered !== asking

  // Succeeded and Failed count the window's runs, as the chart and the list below do; the record
  // totals are all time. Until the counts have answered there is none to caption, and "0 failed"
  // beside a failed load read as a fact. While they are on their way the cards are bars
  // (`MetricCell`), so only a failure is captioned.
  const inWindow = counts ? `in ${windowWords(counts.window)}` : 'not loaded'

  // Nothing configured and nothing run: zeros and an empty table would say nothing, and nothing
  // on this page works until there is a connection, so point at the first step instead, as far
  // as the user may see and take it.
  const fresh =
    counts?.latest_run_at === null &&
    attention.length === 0 &&
    (!canPipelines || fetchedPipelines?.length === 0) &&
    (!canConnections || connections !== null)
  // A pipeline takes both ends, which one connection may be (`roles`). Null while unknown: not
  // everyone may see connections.
  const missing = connections
    ? (['source', 'destination'] as const).filter((r) => !connections.some((c) => c.roles.includes(r)))
    : null

  return (
    <div>
      <div className="page-head">
        <div className="titles">
          <h1>Overview</h1>
          <span className="subtitle">Rows moved and the latest runs across every pipeline.</span>
        </div>
      </div>
      {error && <ErrorText>{error}</ErrorText>}

      {!canRuns ? (
        <div className="card first-step">
          <h2>Nothing to monitor here</h2>
          <p className="muted">
            Your role doesn't include pipelines or their runs. The menu lists what it can open.
          </p>
        </div>
      ) : fresh ? (
        <div className="card first-step">
          <h2>Nothing to monitor yet</h2>
          <p className="muted">
            A pipeline copies one table from a source connection to a destination.{' '}
            {!missing
              ? 'No pipeline has run yet.'
              : missing.length === 2
                ? 'Start by adding a source and a destination connection.'
                : missing.length === 1
                  ? `Next, add a ${missing[0]} connection.`
                  : 'Your connections are in place — create the first pipeline.'}
          </p>
          {missing && missing.length > 0 ? (
            can('connections:create') ? (
              <Link to="/connections/new" className="btn">
                Add a connection
              </Link>
            ) : (
              <p className="muted">Ask an administrator to add one.</p>
            )
          ) : (
            can('pipelines:create') && (
              <Link to="/pipelines/new" className="btn">
                New pipeline
              </Link>
            )
          )}
        </div>
      ) : (
        <>
          {attention.length > 0 && (
            <Notice
              tone="warn"
              title={
                attention.length === 1 ? 'A job needs attention' : `${attention.length} jobs need attention`
              }
            >
              <ul className="notice-list">
                {attention.map(({ job, why, to }) => (
                  <li key={job.id}>
                    <Link to={to} className="link">
                      {job.name}
                    </Link>
                    : {why}
                  </li>
                ))}
              </ul>
            </Notice>
          )}
          <div className="metric-cards">
            <RecordTotals stats={stats} failed={Boolean(errors.stats)} />
            {canPipelines && (
              <MetricCell
                label="Pipelines"
                value={fetchedPipelines ? pipelines.length.toLocaleString('en-US') : '—'}
                sub={fetchedPipelines ? 'configured' : 'not loaded'}
                loading={fetchedPipelines === null && !errors.pipelines}
              />
            )}
            {canConnections && (
              <MetricCell
                label="Connections"
                value={connections ? connections.length.toLocaleString('en-US') : '—'}
                sub={connections ? 'configured' : 'not loaded'}
                loading={connections === null && !errors.connections}
              />
            )}
            <MetricCell
              label="Succeeded"
              value={counts ? counts.succeeded.toLocaleString('en-US') : '—'}
              sub={inWindow}
              tone="ok"
              loading={counts === null && !errors.counts}
            />
            <MetricCell
              label="Failed"
              value={counts ? counts.failed.toLocaleString('en-US') : '—'}
              sub={inWindow}
              tone={counts?.failed ? 'fail' : undefined}
              loading={counts === null && !errors.counts}
            />
          </div>

          {/* The window's runs as bars, over the list whose toggle picks the window. */}
          {counts ? (
            <div className="chart-grid">
              <ChartBoundary loading={<ChartCardSkeleton label="Loading the run counts…" />}>
                <RunCountsChart counts={counts} />
              </ChartBoundary>
            </div>
          ) : (
            !errors.counts && (
              <div className="chart-grid">
                <ChartCardSkeleton label="Loading the run counts…" />
              </div>
            )
          )}

          <div className="list-card">
            <div className="table-filters">
              <div className="list-lead">
                <h2 className="card-title">Recent runs{active > 0 ? ` · ${active} in flight` : ''}</h2>
                <RefreshButton what="recent runs" onRefresh={reload} />
              </div>
              <div className="list-actions">
                <div className="pager-filter">
                  <Segmented
                    name="run-window"
                    ariaLabel="Window"
                    value={window}
                    options={RUN_WINDOWS.map((w) => ({ value: w.value, label: w.label }))}
                    onChange={(v) => url.set({ window: v === DEFAULT_RUN_WINDOW ? null : v, page: null })}
                  />
                </div>
              </div>
            </div>
            <RunsTable
              runs={runs}
              refreshing={refreshing}
              // With the counts failed the list was never asked: no rows are on their way.
              error={errors.runs ?? errors.counts ?? null}
              showPipeline
              empty={{
                title: `No runs in ${windowWords(window)}`,
                note: counts?.latest_run_at
                  ? `The last run was queued ${shortWhen(counts.latest_run_at)}.`
                  : undefined,
                clear:
                  window === '24h'
                    ? undefined
                    : {
                        label: 'Show the last 24 hours',
                        onClick: () => url.set({ window: '24h', page: null }),
                      },
              }}
            />
            <Pagination
              page={page}
              pageSize={pageSize}
              total={total}
              busy={refreshing}
              onPage={(n) => url.set({ page: n })}
              // Back to the first page: a deep page can land past the end of the new paging.
              onPageSize={(n) => url.set({ size: n, page: null })}
            />
          </div>
        </>
      )}
    </div>
  )
}

// The jobs someone should look at: failing (a failed run with no success since), or with a run
// waiting on a person. The server says both; nothing here is worked out from runs.
function jobsNeedingAttention(jobs: Job[]): { job: Job; why: string; to: string }[] {
  return jobs.flatMap((job) => {
    const last = job.last_run
    if (last?.status === 'RUNNING' && last.waiting_since)
      return [
        {
          job,
          why: `its run has waited since ${shortWhen(last.waiting_since)}`,
          to: `/jobs/${job.id}/runs/${last.id}`,
        },
      ]
    if (job.failing_since)
      return [
        {
          job,
          why: `failing since ${shortWhen(job.failing_since)}`,
          to: last ? `/jobs/${job.id}/runs/${last.id}` : `/jobs/${job.id}`,
        },
      ]
    return []
  })
}
