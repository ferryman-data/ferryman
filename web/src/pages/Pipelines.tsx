import { useEffect, useMemo, useState } from 'react'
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
import Select from '../components/Select'
import { standing } from '../lib/dataFlow'
import { useListParams } from '../lib/listParams'

// How a pipeline stands, as the Data flow page words it (`standing`): one rule for "failing" and
// "running" on both.
const STANDINGS: Record<string, (p: Pipeline) => boolean> = {
  failing: (p) => standing({ status: p.status, last_run: p.last_run ?? null }).tone === 'fail',
  running: (p) => standing({ status: p.status, last_run: p.last_run ?? null }).tone === 'running',
  paused: (p) => p.status === 'PAUSED',
  disabled: (p) => p.status === 'DISABLED',
}

export default function Pipelines() {
  const can = useCan()
  const navigate = useNavigate()
  const [pipelines, setPipelines] = useState<Pipeline[] | null>(null)
  const [error, setError] = useState<string | null>(null)
  // In the address, so the connections list can link here filtered to one connection, and Back
  // from a pipeline returns to the filtered list (#285, #290).
  const url = useListParams()
  const filter = url.get('name')
  const standingFilter = url.get('status')
  const connectionId = url.get('connection')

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
  const shown = (pipelines ?? []).filter(
    (p) =>
      p.name.toLowerCase().includes(needle) &&
      (!standingFilter || STANDINGS[standingFilter]?.(p) !== false) &&
      (!connectionId ||
        p.source_connection_id === connectionId ||
        p.destination_connection_id === connectionId),
  )
  // The connections the listed pipelines use, by name: no second request, and nothing the viewer
  // couldn't already read off the rows.
  const connections = useMemo(() => {
    const byId = new Map<string, string>()
    for (const p of pipelines ?? []) {
      byId.set(p.source_connection_id, p.source_connection_name ?? 'Unknown connection')
      byId.set(p.destination_connection_id, p.destination_connection_name ?? 'Unknown connection')
    }
    return [...byId]
      .map(([value, label]) => ({ value, label }))
      .sort((a, b) => a.label.localeCompare(b.label))
  }, [pipelines])
  const filtered = Boolean(needle || standingFilter || connectionId)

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
            onChange={(e) => url.set({ name: e.target.value })}
          />
        </label>
        <div className="pager-filter">
          <span>Status</span>
          <Select
            ariaLabel="Filter by status"
            value={standingFilter}
            placeholder="Any status"
            options={[
              { value: '', label: 'Any status' },
              { value: 'failing', label: 'Failing' },
              { value: 'running', label: 'Running' },
              { value: 'paused', label: 'Paused' },
              { value: 'disabled', label: 'Disabled' },
            ]}
            onChange={(v) => url.set({ status: v })}
          />
        </div>
        <div className="pager-filter">
          <span>Connection</span>
          <Select
            ariaLabel="Filter by connection"
            value={connectionId}
            placeholder="Any connection"
            options={[{ value: '', label: 'Any connection' }, ...connections]}
            onChange={(v) => url.set({ connection: v })}
          />
        </div>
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
                title={
                  needle && !standingFilter && !connectionId
                    ? `No pipelines match “${filter}”`
                    : 'No pipelines match these filters'
                }
                clear={{
                  label: filtered && (standingFilter || connectionId) ? 'Clear filters' : 'Clear filter',
                  onClick: () => url.set({ name: null, status: null, connection: null }),
                }}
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
