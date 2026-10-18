import { useEffect, useState } from 'react'
import { useCan } from '../auth/permissions'
import { Link, useNavigate } from 'react-router-dom'
import { api, type Pipeline } from '../api/client'
import { isActive, pipelineStatusClass, relativeTime, statusClass, statusLabel } from '../lib/runs'
import { scheduleText } from '../lib/schedule'
import { writesToText } from '../lib/target'
import PipelineActions from '../components/PipelineActions'
import { loadFailed } from '../lib/errors'
import { listStatus } from '../lib/listState'
import { useLatestRequest } from '../lib/latest'
import { usePolling } from '../lib/usePolling'
import StageProgress from '../components/StageProgress'

export default function Pipelines() {
  const can = useCan()
  const navigate = useNavigate()
  const [pipelines, setPipelines] = useState<Pipeline[] | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [filter, setFilter] = useState('')

  const beginRequest = useLatestRequest()
  const load = () => {
    // Latest wins: polling overlaps with the reloads an action triggers.
    const isCurrent = beginRequest()
    api
      .listPipelines()
      .then((p) => {
        if (!isCurrent()) return
        setPipelines(p)
        setError(null)
      })
      .catch((e) => {
        if (isCurrent()) setError(loadFailed('pipelines', e))
      })
  }
  useEffect(load, [beginRequest])

  // Follow a queued or running pipeline without a reload; stops once none is in flight.
  usePolling(load, (pipelines ?? []).some((p) => p.last_run != null && isActive(p.last_run.status)))

  const needle = filter.trim().toLowerCase()
  const shown = (pipelines ?? []).filter((p) => p.name.toLowerCase().includes(needle))

  return (
    <div>
      <div className="page-head">
        <div className="titles">
          <h1>Pipelines</h1>
          <span className="subtitle">Configured data routes from source to destination.</span>
        </div>
        {can('pipelines:create') && (
          <Link to="/pipelines/new" className="btn">
            + New pipeline
          </Link>
        )}
      </div>
      {error && <p className="error">{error}</p>}
      <div className="table-filters">
        <input
          type="search"
          className="name-filter"
          placeholder="Filter by name"
          aria-label="Filter pipelines by name"
          value={filter}
          onChange={(e) => setFilter(e.target.value)}
        />
      </div>
      <div className="table-scroll">
        <table className="grid">
          <thead>
            <tr>
              <th className="grow">Name</th>
              <th className="opt-col">Stream</th>
              <th className="opt-col">Writes to</th>
              <th>Read</th>
              <th className="opt-col">Write</th>
              <th className="opt-col">Schedule</th>
              <th>Last run</th>
              <th>Status</th>
              <th className="actions-cell" />
            </tr>
          </thead>
          <tbody>
            {shown.map((p) => (
              <tr
                key={p.id}
                className="clickable"
                onClick={(e) => {
                  // A click on the name link navigates by itself; the row must not push it again.
                  if (!(e.target as HTMLElement).closest('a')) navigate(`/pipelines/${p.id}`)
                }}
              >
                <td className="grow">
                  <Link to={`/pipelines/${p.id}`} className="link" title={p.name}>
                    {p.name}
                  </Link>
                </td>
                <td className="mono opt-col">{p.stream}</td>
                <td className="mono opt-col">{writesToText(p.writes_to)}</td>
                <td><span className="tag">{p.read_strategy}</span></td>
                <td className="opt-col">
                  <span className="tag">{p.write_mode}</span>
                </td>
                <td className="opt-col">{scheduleText(p.schedule_type, p.schedule_config)}</td>
                <td className="last-run">
                  {p.last_run ? (
                    <>
                      <span className={statusClass(p.last_run.status)}>{statusLabel(p.last_run.status)}</span>
                      <StageProgress status={p.last_run.status} />{' '}
                      <span className="muted small">{relativeTime(p.last_run.queued_at)}</span>
                    </>
                  ) : (
                    <span className="muted">Never</span>
                  )}
                </td>
                <td><span className={pipelineStatusClass(p.status)}>{statusLabel(p.status)}</span></td>
                <td className="actions-cell" onClick={(e) => e.stopPropagation()}>
                  <PipelineActions pipeline={p} onChanged={load} />
                </td>
              </tr>
            ))}
            {listStatus(pipelines, error) === 'loading' && (
              <tr>
                <td colSpan={9} className="muted">
                  Loading…
                </td>
              </tr>
            )}
            {pipelines && pipelines.length > 0 && shown.length === 0 && (
              <tr>
                <td colSpan={9} className="muted">
                  No pipelines match “{filter}”.
                </td>
              </tr>
            )}
            {listStatus(pipelines, error) === 'empty' && (
              <tr>
                <td colSpan={9} className="empty">
                  <span className="empty-t">No pipelines yet</span>
                  Create one to start routing data.
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </div>
    </div>
  )
}
