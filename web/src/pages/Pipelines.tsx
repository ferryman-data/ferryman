import { useCallback, useEffect, useMemo, useState } from 'react'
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
import { behaviorName, behaviorTagClass } from '../lib/behaviorTags'
import StageProgress from '../components/StageProgress'
import Tooltip, { FullText } from '../components/Tooltip'
import { SourceIcon } from '../components/ConnectorIcon'
import EmptyRow from '../components/EmptyRow'
import ErrorText from '../components/ErrorText'
import NameFilter from '../components/NameFilter'
import Select from '../components/Select'
import SortHeader from '../components/SortHeader'
import { nextSort, type SortDir } from '../lib/sort'
import { standing } from '../lib/dataFlow'
import { useListParams } from '../lib/listParams'
import { useMatches } from '../lib/useMatches'
import { SkeletonRows } from '../components/Skeleton'
import { useRowSlide } from '../lib/useRowSlide'
import RefreshButton from '../components/RefreshButton'
import ListFoot from '../components/ListFoot'
import { PlusIcon } from '../components/ActionIcons'
import TableScroll from '../components/TableScroll'

// How a pipeline stands, as the Data flow page words it (`standing`): one rule for "failing" and
// "running" on both, and its connection's state counts as its own.
const standingOf = (p: Pipeline) =>
  standing({ status: p.status, last_run: p.last_run ?? null, held_by: p.held_by })
const STANDINGS: Record<string, (p: Pipeline) => boolean> = {
  failing: (p) => standingOf(p).tone === 'fail',
  running: (p) => standingOf(p).tone === 'running',
  paused: (p) => standingOf(p).text === 'Paused',
  disabled: (p) => standingOf(p).text === 'Disabled',
}

// When a pipeline last ran, for sorting; none for one that never has.
const lastRan = (p: Pipeline) => {
  const at = p.last_run?.queued_at ?? p.last_run?.completed_at
  return at ? new Date(at).getTime() : null
}
const byText = (text: (p: Pipeline) => string) => (dir: SortDir) => (a: Pipeline, b: Pipeline) =>
  (dir === 'asc' ? 1 : -1) * text(a).localeCompare(text(b), 'en-US', { sensitivity: 'base' }) ||
  a.name.localeCompare(b.name, 'en-US')

// The columns that sort the list, each with the order its first press gives: names from A, the
// last run from the newest. A pipeline that never ran comes last either way.
const SORTS: Record<
  string,
  { first: SortDir; compare: (dir: SortDir) => (a: Pipeline, b: Pipeline) => number }
> = {
  name: { first: 'asc', compare: byText((p) => p.name) },
  read: { first: 'asc', compare: byText((p) => behaviorName(p.read_strategy)) },
  write: { first: 'asc', compare: byText((p) => behaviorName(p.write_mode)) },
  last_run: {
    first: 'desc',
    compare: (dir) => (a, b) => {
      const [x, y] = [lastRan(a), lastRan(b)]
      if (x === null || y === null)
        return x === y ? a.name.localeCompare(b.name, 'en-US') : x === null ? 1 : -1
      return (dir === 'asc' ? x - y : y - x) || a.name.localeCompare(b.name, 'en-US')
    },
  },
}

// Where a heading that sorts is hidden: the Read and Write columns go below 1600px (`wide-col`),
// and on a phone the whole head does. The same breakpoint as `.wide-col` in index.css.
const HIDDEN_HEADINGS_QUERY = '(width < 1600px)'

// Every order the headings can give, as a list, for where a heading isn't on screen: each
// column in both directions, so a sort that came with the address always has a name here.
const SORT_CHOICES = [
  { value: '', label: 'As listed' },
  { value: 'name:asc', label: 'Name, A to Z' },
  { value: 'name:desc', label: 'Name, Z to A' },
  { value: 'last_run:desc', label: 'Last run, newest first' },
  { value: 'last_run:asc', label: 'Last run, oldest first' },
  { value: 'read:asc', label: 'Read strategy, A to Z' },
  { value: 'read:desc', label: 'Read strategy, Z to A' },
  { value: 'write:asc', label: 'Write mode, A to Z' },
  { value: 'write:desc', label: 'Write mode, Z to A' },
]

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
  const sourceId = url.get('source')
  const destinationId = url.get('destination')
  // Either end: what the Connections page's count links here with. It has no picker of its own.
  const connectionId = url.get('connection')

  const beginRequest = useLatestRequest()
  const load = useCallback(() => {
    // Latest wins: polling overlaps with the reloads an action triggers.
    const isCurrent = beginRequest()
    return api
      .listPipelines()
      .then((p) => {
        if (!isCurrent()) return
        setPipelines(p)
        setError(null)
      })
      .catch((e) => {
        if (isCurrent()) setError(loadFailed('pipelines', e))
      })
  }, [beginRequest])
  useEffect(() => {
    void load()
  }, [load])

  // Follow a queued or running pipeline without a reload; stops once none is in flight.
  usePolling(
    load,
    (pipelines ?? []).some((p) => p.last_run != null && isActive(p.last_run.status)),
  )

  const needle = filter.trim().toLowerCase()
  // Only a filter this page offers: the address is anyone's to type, and `__proto__` is a key
  // every object answers to.
  const knownStanding = Object.hasOwn(STANDINGS, standingFilter)
  const shown = (pipelines ?? []).filter(
    (p) =>
      p.name.toLowerCase().includes(needle) &&
      (!knownStanding || STANDINGS[standingFilter](p)) &&
      (!sourceId || p.source_connection_id === sourceId) &&
      (!destinationId || p.destination_connection_id === destinationId) &&
      (!connectionId ||
        p.source_connection_id === connectionId ||
        p.destination_connection_id === connectionId),
  )
  // Sorted in the browser: the list is whole. Unsorted is the order the server gave.
  const sortKey = url.get('sort')
  const sort = Object.hasOwn(SORTS, sortKey)
    ? { key: sortKey, dir: (url.get('dir') === 'desc' ? 'desc' : 'asc') as SortDir }
    : null
  const rows = sort ? [...shown].sort(SORTS[sort.key].compare(sort.dir)) : shown
  // A new order slides the rows to their places instead of jumping them there.
  const tbody = useRowSlide(rows.map((p) => p.id))
  const heading = (key: string, label: string, className?: string) => (
    <SortHeader
      label={label}
      className={className}
      dir={sort?.key === key ? sort.dir : null}
      onSort={() => {
        const next = nextSort(sort, key, SORTS[key].first)
        url.set({ sort: next?.key ?? null, dir: next?.dir === 'desc' ? 'desc' : null })
      }}
    />
  )
  // The connections the listed pipelines read from and those they write to, by name: no second
  // request, and nothing the viewer couldn't already read off the rows.
  const { sources, destinations, names } = useMemo(() => {
    const [reads, writes] = [new Map<string, string>(), new Map<string, string>()]
    for (const p of pipelines ?? []) {
      reads.set(p.source_connection_id, p.source_connection_name ?? 'Unknown connection')
      writes.set(p.destination_connection_id, p.destination_connection_name ?? 'Unknown connection')
    }
    const choices = (byId: Map<string, string>) =>
      [...byId].map(([value, label]) => ({ value, label })).sort((a, b) => a.label.localeCompare(b.label))
    return { sources: choices(reads), destinations: choices(writes), names: new Map([...reads, ...writes]) }
  }, [pipelines])
  // An empty list asks one more thing, and only of someone who may see connections: whether
  // there is anything to build a pipeline on. Null: not asked, not answered or not allowed, and
  // then the page offers what it always did.
  const empty = pipelines !== null && pipelines.length === 0
  const canSeeConnections = can('connections:view')
  const [ends, setEnds] = useState<{ source: boolean; destination: boolean } | null>(null)
  // Refresh asks again: the list stays empty while someone adds the connections elsewhere, and
  // nothing else here would change to ask.
  const [refreshes, setRefreshes] = useState(0)
  useEffect(() => {
    if (!empty || !canSeeConnections) return
    let stale = false
    api
      .listConnections()
      .then((list) => {
        if (stale) return
        setEnds({
          source: list.some((c) => c.roles.includes('source')),
          destination: list.some((c) => c.roles.includes('destination')),
        })
      })
      // Its failure changes nothing here: the list itself loaded, and the wizard says what it lacks.
      .catch(() => {})
    return () => {
      stale = true
    }
  }, [empty, canSeeConnections, refreshes])
  const nothingToConnect = empty && ends !== null && !(ends.source && ends.destination)
  const byEnd = Boolean(sourceId || destinationId || connectionId)
  const headingsHidden = useMatches(HIDDEN_HEADINGS_QUERY)

  return (
    <div>
      <div className="page-head">
        <div className="titles">
          <h1>Pipelines</h1>
          <span className="subtitle">Configured data routes from source to destination.</span>
        </div>
      </div>
      {error && <ErrorText>{error}</ErrorText>}
      <div className="list-card">
        <div className="table-filters">
          <div className="list-lead">
            <RefreshButton
              what="pipelines"
              onRefresh={() => {
                setRefreshes((n) => n + 1)
                return load()
              }}
            />
          </div>
          <div className="list-actions">
            <NameFilter
              ariaLabel="Filter pipelines by name"
              value={filter}
              onChange={(v) => url.set({ name: v })}
            />
            {/* No visible word: "All statuses" says what it is, and its name is the Select's. */}
            <div className="pager-filter">
              <Select
                ariaLabel="Filter by status"
                value={standingFilter}
                placeholder="All statuses"
                options={[
                  { value: '', label: 'All statuses' },
                  { value: 'failing', label: 'Failing' },
                  { value: 'running', label: 'Running' },
                  { value: 'paused', label: 'Paused' },
                  { value: 'disabled', label: 'Disabled' },
                ]}
                onChange={(v) => url.set({ status: v })}
              />
            </div>
            <div className="pager-filter">
              <span>Source</span>
              <Select
                ariaLabel="Filter by source"
                value={sourceId}
                placeholder="All sources"
                options={[{ value: '', label: 'All sources' }, ...sources]}
                onChange={(v) => url.set({ source: v })}
              />
            </div>
            <div className="pager-filter">
              <span>Destination</span>
              <Select
                ariaLabel="Filter by destination"
                value={destinationId}
                placeholder="All destinations"
                options={[{ value: '', label: 'All destinations' }, ...destinations]}
                onChange={(v) => url.set({ destination: v })}
              />
            </div>
            {/* Wherever a heading that sorts is hidden (Read and Write below 1600px, every one on a
            phone's cards): the same sort, from a list. */}
            {headingsHidden && (
              <div className="pager-filter">
                <span>Sort</span>
                <Select
                  ariaLabel="Sort pipelines"
                  value={sort ? `${sort.key}:${sort.dir}` : ''}
                  options={SORT_CHOICES}
                  onChange={(v) => {
                    const [key, dir] = v.split(':')
                    url.set({ sort: key || null, dir: dir === 'desc' ? 'desc' : null })
                  }}
                />
              </div>
            )}
            {can('pipelines:create') &&
              (nothingToConnect ? (
                // Its wizard couldn't get past its first field: said here, not found out there.
                <Tooltip text="New pipeline" reason="Add a source and a destination connection first">
                  <Link to="/pipelines/new" className="btn">
                    <PlusIcon />
                    New pipeline
                  </Link>
                </Tooltip>
              ) : (
                <Link to="/pipelines/new" className="btn">
                  <PlusIcon />
                  New pipeline
                </Link>
              ))}
          </div>
        </div>
        {connectionId && (
          <p className="list-help">
            Only the pipelines that read from or write to {names.get(connectionId) ?? 'one connection'}.{' '}
            <button type="button" className="link" onClick={() => url.set({ connection: null })}>
              Show every pipeline
            </button>
          </p>
        )}
        <TableScroll>
          <table className="grid">
            <thead>
              <tr>
                {heading('name', 'Name', 'grow')}
                <th className="opt-col">Route</th>
                {heading('read', 'Read', 'wide-col')}
                {heading('write', 'Write', 'wide-col')}
                <th className="opt-col">Schedule</th>
                {heading('last_run', 'Last run')}
                <th className="actions-cell" />
              </tr>
            </thead>
            <tbody ref={tbody}>
              {rows.map((p) => (
                <tr
                  key={p.id}
                  data-row={p.id}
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
                      {p.usable === false && <span className="tag word restricted-tag">Restricted</span>}
                      {p.status !== 'ACTIVE' ? (
                        <span className={pipelineStatusClass(p.status)}>{statusLabel(p.status)}</span>
                      ) : (
                        // Active itself, and held: its connection is paused or disabled (#484).
                        p.held_by && (
                          <>
                            <span className={pipelineStatusClass(p.held_by.state)}>
                              {statusLabel(p.held_by.state)}
                            </span>
                            <span className="muted small">by {p.held_by.connection_name}</span>
                          </>
                        )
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
                    <span className={behaviorTagClass(p.read_strategy)}>{behaviorName(p.read_strategy)}</span>
                  </td>
                  <td className="wide-col" data-label="Write">
                    <span className={behaviorTagClass(p.write_mode)}>{behaviorName(p.write_mode)}</span>
                  </td>
                  <td className="opt-col" data-label="Schedule">
                    {scheduleText(p.schedule_type, p.schedule_config)}
                  </td>
                  <td className="last-run" data-label="Last run">
                    {p.last_run ? (
                      <span className="run-when">
                        <span className="run-at">
                          <span className={statusClass(p.last_run.status)}>
                            {statusLabel(p.last_run.status)}
                          </span>
                          <span className="muted small">{relativeTime(p.last_run.queued_at)}</span>
                        </span>
                        <StageProgress status={p.last_run.status} />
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
              {listStatus(pipelines, error) === 'loading' && <SkeletonRows />}
              {pipelines && pipelines.length > 0 && shown.length === 0 && (
                <EmptyRow
                  colSpan={7}
                  title={
                    needle && !standingFilter && !byEnd
                      ? `No pipelines match “${filter}”`
                      : 'No pipelines match these filters'
                  }
                  clear={{
                    label: standingFilter || byEnd ? 'Clear filters' : 'Clear filter',
                    onClick: () =>
                      url.set({
                        name: null,
                        status: null,
                        source: null,
                        destination: null,
                        connection: null,
                      }),
                  }}
                />
              )}
              {listStatus(pipelines, error) === 'empty' && (
                <EmptyRow colSpan={7} title="No pipelines yet">
                  {nothingToConnect ? (
                    <>
                      A pipeline needs a source and a destination connection.{' '}
                      {can('connections:create') ? 'Add those first.' : 'Ask an administrator to add them.'}
                      {can('connections:create') && (
                        <span className="empty-action">
                          <Link to="/connections/new" className="btn-secondary">
                            New connection
                          </Link>
                        </span>
                      )}
                    </>
                  ) : (
                    'Create one to start routing data.'
                  )}
                </EmptyRow>
              )}
            </tbody>
          </table>
        </TableScroll>
        <ListFoot
          shown={rows.length}
          total={pipelines?.length ?? null}
          noun={['pipeline', 'pipelines']}
          order={sort ? SORT_CHOICES.find((c) => c.value === `${sort.key}:${sort.dir}`)?.label : null}
        />
      </div>
      {/* Said once under the table, as on Connections: a tag can't take focus. */}
      {(pipelines ?? []).some((p) => p.usable === false) && (
        <p className="muted small">
          Restricted: a connection of it is for teams you are not in, so you can see the pipeline but not
          change or run it.
        </p>
      )}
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
