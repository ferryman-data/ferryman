import { useCallback, useEffect, useMemo, useState } from 'react'
import { useCan } from '../auth/permissions'
import { Link } from 'react-router-dom'
import { api, type Connection, type Pipeline, type Run } from '../api/client'
import RunsTable from '../components/RunsTable'
import { loadFailed } from '../lib/errors'
import { useErrorSlots } from '../lib/errorSlots'
import { useLatestRequest } from '../lib/latest'
import { isActive } from '../lib/runs'
import { usePolling } from '../lib/usePolling'

const fmt = (n: number) => n.toLocaleString()

export default function Overview() {
  const can = useCan()
  const [fetchedRuns, setRuns] = useState<Run[] | null>(null)
  const runs = fetchedRuns ?? []
  const [fetchedPipelines, setPipelines] = useState<Pipeline[] | null>(null)
  const pipelines = useMemo(() => fetchedPipelines ?? [], [fetchedPipelines])
  const [connections, setConnections] = useState<Connection[] | null>(null)
  const [error, setErrorFor, errors] = useErrorSlots()
  const beginRunsRequest = useLatestRequest()

  const loadRuns = useCallback(() => {
    // Latest wins, and a successful poll clears an earlier failure of its own.
    const isCurrent = beginRunsRequest()
    api
      .listRuns({ limit: 50 })
      .then((p) => {
        if (!isCurrent()) return
        setRuns(p.items)
        setErrorFor('runs', null)
      })
      .catch((e) => {
        if (isCurrent()) setErrorFor('runs', loadFailed('runs', e))
      })
  }, [beginRunsRequest, setErrorFor])

  useEffect(() => {
    loadRuns()
    api
      .listPipelines()
      .then(setPipelines)
      .catch((e) => setErrorFor('pipelines', loadFailed('pipelines', e)))
    api
      .listConnections()
      .then(setConnections)
      .catch((e) => setErrorFor('connections', loadFailed('connections', e)))
  }, [loadRuns, setErrorFor])

  // Follow a queued or running run without a reload; stops once none is in flight.
  usePolling(
    loadRuns,
    (fetchedRuns ?? []).some((r) => isActive(r.status)),
  )

  const names = useMemo(() => Object.fromEntries(pipelines.map((p) => [p.id, p.name])), [pipelines])
  const succeeded = runs.filter((r) => r.status === 'SUCCEEDED').length
  const failed = runs.filter((r) => r.status === 'FAILED' || r.status === 'CONFIG_ERROR').length
  const active = runs.filter((r) =>
    ['QUEUED', 'CLAIMED', 'RUNNING', 'STAGED', 'MERGING'].includes(r.status),
  ).length
  const extracted = runs.reduce((s, r) => s + (r.records_extracted || 0), 0)
  const written = runs.reduce((s, r) => s + (r.records_written || 0), 0)

  // Nothing configured and nothing run: zeros and an empty table would say nothing, and nothing
  // on this page works until there is a connection, so point at the first step instead.
  const fresh = fetchedRuns?.length === 0 && fetchedPipelines?.length === 0 && connections !== null

  return (
    <div>
      <div className="page-head">
        <div className="titles">
          <h1>Overview</h1>
          {runs.length > 0 && (
            <span className="subtitle">
              Totals over the last {runs.length} {runs.length === 1 ? 'run' : 'runs'}.
            </span>
          )}
        </div>
      </div>
      {error && <p className="error">{error}</p>}

      {fresh ? (
        <div className="card first-step">
          <h2>Nothing to monitor yet</h2>
          <p className="muted">
            A pipeline copies one table from a source connection to a destination.{' '}
            {connections.length === 0
              ? 'Start by adding a source and a destination connection.'
              : 'Your connections are in place — create the first pipeline.'}
          </p>
          {connections.length === 0 ? (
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
          <div className="metric-strip">
            <div className="cell">
              <div className="k">Records extracted</div>
              <div className="n">{fmt(extracted)}</div>
              <div className="sub">pulled from sources</div>
            </div>
            <div className="cell">
              <div className="k">Records written</div>
              <div className="n">{fmt(written)}</div>
              <div className="sub">merged into destinations</div>
            </div>
            <div className="cell">
              <div className="k">Pipelines</div>
              <div className="n">{pipelines.length}</div>
              <div className="sub">configured</div>
            </div>
            <div className="cell">
              <div className="k">Succeeded</div>
              <div className="n ok">{succeeded}</div>
              <div className="sub">recent</div>
            </div>
            <div className="cell">
              <div className="k">Failed</div>
              <div className={failed ? 'n fail' : 'n'}>{failed}</div>
              <div className="sub">recent</div>
            </div>
          </div>

          <div className="label">Recent runs{active > 0 ? ` · ${active} in flight` : ''}</div>
          <RunsTable
            runs={fetchedRuns && fetchedRuns.slice(0, 15)}
            error={errors.runs ?? null}
            pipelineName={(id) => names[id] ?? id.slice(0, 8)}
          />
        </>
      )}
    </div>
  )
}
