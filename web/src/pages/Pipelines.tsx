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
import { behaviorTagClass } from '../lib/behaviorTags'
import StageProgress from '../components/StageProgress'
import { FullText } from '../components/Tooltip'
import { SourceIcon } from '../components/ConnectorIcon'
import EmptyRow from '../components/EmptyRow'
import ErrorText from '../components/ErrorText'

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
  usePolling(
    load,
    (pipelines ?? []).some((p) => p.last_run != null && isActive(p.last_run.status)),
  )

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
            New pipeline
          </Link>
        )}
      </div>
      {error && <ErrorText>{error}</ErrorText>}
      <div className="table-filters">
        {/* A visible name, like the other filters; the accessible name contains it. */}
        <label className="pager-filter">
          <span>Name</span>
          <input
            type="search"
            className="name-filter"
            aria-label="Filter pipelines by name"
            value={filter}
            onChange={(e) => setFilter(e.target.value)}
          />
        </label>
      </div>
      <div className="table-scroll">
        <table className="grid">
          <thead>
            <tr>
              <th className="grow">Name</th>
              <th className="opt-col">Route</th>
              <th className="wide-col">Read</th>
              <th className="wide-col">Write</th>
              <th className="opt-col">Schedule</th>
              <th>Last run</th>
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
                  {/* The status shows only when it isn't the normal one: a column of "Active"
                      took 84px the route and the name needed at 1280px. */}
                  <span className="name-cell">
                    {/* A 24px slot for every row's icon, so the names line up whatever it draws. */}
                    <span className="icon-slot">
                      <SourceIcon
                        connector={p.source_connector}
                        fileFormat={
                          (p.read_config?.options as Record<string, unknown> | undefined)?.file_format
                        }
                      />
                    </span>
                    <FullText text={p.name}>
                      <Link to={`/pipelines/${p.id}`} className="link">
                        {p.name}
                      </Link>
                    </FullText>
                    {p.status !== 'ACTIVE' && (
                      <span className={pipelineStatusClass(p.status)}>{statusLabel(p.status)}</span>
                    )}
                  </span>
                </td>
                <td className="opt-col card-full" data-label="Route">
                  <RouteCell
                    from={p.reads_from ? writesToText(p.reads_from) : p.stream}
                    to={writesToText(p.writes_to)}
                  />
                </td>
                <td className="wide-col" data-label="Read">
                  <span className={behaviorTagClass(p.read_strategy)}>{p.read_strategy}</span>
                </td>
                <td className="wide-col" data-label="Write">
                  <span className={behaviorTagClass(p.write_mode)}>{p.write_mode}</span>
                </td>
                <td className="opt-col" data-label="Schedule">
                  {scheduleText(p.schedule_type, p.schedule_config)}
                </td>
                <td className="last-run" data-label="Last run">
                  {p.last_run ? (
                    <span className="run-when">
                      <span className={statusClass(p.last_run.status)}>{statusLabel(p.last_run.status)}</span>
                      <StageProgress status={p.last_run.status} />{' '}
                      <span className="muted small">{relativeTime(p.last_run.queued_at)}</span>
                    </span>
                  ) : (
                    <span className="muted">Never</span>
                  )}
                </td>
                <td className="actions-cell" onClick={(e) => e.stopPropagation()}>
                  <PipelineActions pipeline={p} onChanged={load} />
                </td>
              </tr>
            ))}
            {listStatus(pipelines, error) === 'loading' && (
              <tr>
                <td colSpan={7} className="muted">
                  Loading…
                </td>
              </tr>
            )}
            {pipelines && pipelines.length > 0 && shown.length === 0 && (
              <EmptyRow
                colSpan={7}
                title={`No pipelines match “${filter}”`}
                clear={{ label: 'Clear filter', onClick: () => setFilter('') }}
              />
            )}
            {listStatus(pipelines, error) === 'empty' && (
              <EmptyRow colSpan={7} title="No pipelines yet">
                Create one to start routing data.
              </EmptyRow>
            )}
          </tbody>
        </table>
      </div>
    </div>
  )
}

function RouteCell({ from, to }: { from: string; to: string }) {
  return (
    <FullText text={`${from} → ${to}`}>
      <span className="route-cell mono">
        <span className="cap">{from}</span>
        <svg className="arrow" width="16" height="12" viewBox="0 0 24 16" aria-label="to" role="img">
          <path
            d="M2 8h18M15 3l5 5-5 5"
            fill="none"
            stroke="currentColor"
            strokeWidth="1.5"
            strokeLinecap="round"
            strokeLinejoin="round"
          />
        </svg>
        <span className="cap">{to}</span>
      </span>
    </FullText>
  )
}
