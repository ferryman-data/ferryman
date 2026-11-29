import { useCallback, useEffect, useMemo, useState } from 'react'
import { useCan } from '../auth/permissions'
import { Link } from 'react-router-dom'
import { api, type Connection, type Job, type Pipeline, type Run, type RunStats } from '../api/client'
import MetricCell from '../components/MetricCell'
import Notice from '../components/Notice'
import RecordTotals from '../components/RecordTotals'
import RunsTable from '../components/RunsTable'
import { loadFailed } from '../lib/errors'
import { useErrorSlots } from '../lib/errorSlots'
import { useLatestRequest } from '../lib/latest'
import { isActive, shortWhen } from '../lib/runs'
import { usePolling } from '../lib/usePolling'
import ErrorText from '../components/ErrorText'
import RefreshButton from '../components/RefreshButton'

export default function Overview() {
  const can = useCan()
  // Each section is fetched and shown only for what it needs (#138): the page has no guard of
  // its own, and a role may hold none of these. pipelines:view implies runs:view.
  const canRuns = can('runs:view')
  const canPipelines = can('pipelines:view')
  const canConnections = can('connections:view')
  const [fetchedRuns, setRuns] = useState<Run[] | null>(null)
  const runs = fetchedRuns ?? []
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
    const runsAnswered = api
      .listRuns({ limit: 50 })
      .then((p) => {
        if (!isCurrent()) return
        setRuns(p.items)
        setErrorFor('runs', null)
      })
      .catch((e) => {
        if (isCurrent()) setErrorFor('runs', loadFailed('runs', e))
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
    // Refresh is busy until both have answered.
    return Promise.all([runsAnswered, statsAnswered])
  }, [canRuns, beginRunsRequest, beginStatsRequest, setErrorFor])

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
  }, [reload, canPipelines, canConnections, setErrorFor])

  // Follow a queued or running run, a job's too (one of SQL alone has no pipeline run), without
  // a reload; stops once none is in flight.
  usePolling(
    reload,
    (fetchedRuns ?? []).some((r) => isActive(r.status)) ||
      (jobs ?? []).some((j) => j.last_run?.status === 'RUNNING'),
  )

  const attention = jobsNeedingAttention(jobs ?? [])
  const succeeded = runs.filter((r) => r.status === 'SUCCEEDED').length
  const failed = runs.filter((r) => r.status === 'FAILED' || r.status === 'CONFIG_ERROR').length
  const active = runs.filter((r) => isActive(r.status)).length

  // Succeeded and Failed count the recent runs listed below; the record totals are all time.
  // Until the runs have answered there is no count to caption, and "no runs yet" beside a
  // failed load read as a fact: an operator saw "0 failed" on a page that could not load. While
  // they are on their way the cards are bars (`MetricCell`), so only a failure is captioned.
  const recentWindow =
    fetchedRuns === null
      ? 'not loaded'
      : runs.length === 0
        ? 'no runs yet'
        : `of the last ${runs.length} ${runs.length === 1 ? 'run' : 'runs'}`

  // Nothing configured and nothing run: zeros and an empty table would say nothing, and nothing
  // on this page works until there is a connection, so point at the first step instead, as far
  // as the user may see and take it.
  const fresh =
    fetchedRuns?.length === 0 &&
    attention.length === 0 &&
    (!canPipelines || fetchedPipelines?.length === 0) &&
    (!canConnections || connections !== null)
  const noConnections = connections?.length === 0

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
            {noConnections
              ? 'Start by adding a source and a destination connection.'
              : connections
                ? 'Your connections are in place — create the first pipeline.'
                : 'No pipeline has run yet.'}
          </p>
          {noConnections ? (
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
              value={fetchedRuns ? succeeded.toLocaleString('en-US') : '—'}
              sub={recentWindow}
              tone="ok"
              loading={fetchedRuns === null && !errors.runs}
            />
            <MetricCell
              label="Failed"
              value={fetchedRuns ? failed.toLocaleString('en-US') : '—'}
              sub={recentWindow}
              tone={failed ? 'fail' : undefined}
              loading={fetchedRuns === null && !errors.runs}
            />
          </div>

          <h2 className="label">Recent runs{active > 0 ? ` · ${active} in flight` : ''}</h2>
          <div className="list-card">
            <div className="table-filters">
              <div className="list-actions">
                <RefreshButton what="recent runs" onRefresh={reload} />
              </div>
            </div>
            <RunsTable
              runs={fetchedRuns && fetchedRuns.slice(0, 15)}
              error={errors.runs ?? null}
              showPipeline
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
