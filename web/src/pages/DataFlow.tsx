import { useCan } from '../auth/permissions'
import { useCallback, useEffect, useId, useMemo, useRef, useState } from 'react'
import { Link, useNavigate, useSearchParams } from 'react-router-dom'
import { api, type DataFlow as Flow, type FlowWindow } from '../api/client'
import EmptyRow from '../components/EmptyRow'
import LineageDiagram from '../components/LineageDiagram'
import MetricCell from '../components/MetricCell'
import Select from '../components/Select'
import Segmented from '../components/Segmented'
import RefreshButton from '../components/RefreshButton'
import { FullText } from '../components/Tooltip'
import {
  connectionLineage,
  count,
  pipelinesOf,
  readsText,
  standing,
  tableLineage,
  TONE_CLASS,
  WINDOWS,
  writesText,
} from '../lib/dataFlow'
import { loadFailed } from '../lib/errors'
import { useErrorSlots } from '../lib/errorSlots'
import { useLatestRequest } from '../lib/latest'
import { listStatus } from '../lib/listState'
import { isActive, shortWhen } from '../lib/runs'
import { routeEndText } from '../lib/target'
import { useMatches } from '../lib/useMatches'
import { usePolling } from '../lib/usePolling'
import ErrorText from '../components/ErrorText'
import { SkeletonRows } from '../components/Skeleton'
import TableScroll from '../components/TableScroll'

// Below this the diagram's columns of cards can't sit side by side; the table shows instead. The
// same breakpoint as the list tables' cards.
const PHONE_QUERY = '(width <= 640px)'

const isWindow = (v: string | null): v is FlowWindow => WINDOWS.some((w) => w.value === v)

// Data flow (#212): how data moves from the tables pipelines read, through the pipelines, to the
// tables they write, a lineage diagram with the rows moved in the window on its cards. First
// connection to connection; a connection chosen shows its tables and pipelines.
export default function DataFlow() {
  const navigate = useNavigate()
  const canJobs = useCan()('jobs:view')
  const [params, setParams] = useSearchParams()
  const flowWindow = isWindow(params.get('window')) ? (params.get('window') as FlowWindow) : '24h'
  const chosen = params.get('connection')
  const view = params.get('view') === 'table' ? 'table' : 'diagram'
  const [flow, setFlow] = useState<Flow | null>(null)
  const [error, setErrorFor] = useErrorSlots()
  const beginRequest = useLatestRequest()
  const phone = useMatches(PHONE_QUERY)
  const heading = useRef<HTMLHeadingElement>(null)
  const headingId = useId()

  const load = useCallback(() => {
    const isCurrent = beginRequest()
    return api
      .dataFlow(flowWindow)
      .then((f) => {
        if (!isCurrent()) return
        setFlow(f)
        setErrorFor('flow', null)
      })
      .catch((e) => {
        if (isCurrent()) setErrorFor('flow', loadFailed('the data flow', e))
      })
  }, [flowWindow, beginRequest, setErrorFor])
  useEffect(() => {
    void load()
  }, [load])

  const set = (changes: Record<string, string | null>) => {
    const next = new URLSearchParams(params)
    for (const [k, v] of Object.entries(changes)) {
      if (v === null) next.delete(k)
      else next.set(k, v)
    }
    setParams(next)
  }

  // Into a connection or back out: the node or button pressed is gone, so focus goes to the
  // heading that now names what the diagram shows.
  const show = (connection: string | null) => {
    set({ connection })
    requestAnimationFrame(() => heading.current?.focus())
  }

  // An answer for another window is never shown under this one's name: until this window's
  // arrives, or if it fails, there is none.
  const current = flow?.window === flowWindow ? flow : null
  const pipelines = current?.pipelines ?? null

  // Follow a queued or running pipeline without a reload; stops once none is in flight.
  usePolling(
    load,
    (pipelines ?? []).some((p) => p.last_run != null && isActive(p.last_run.status)),
  )
  // A connection no pipeline uses any more (or a stale link) shows every connection instead.
  const connection =
    chosen && pipelines
      ? pipelines.find((p) => p.source_connection_id === chosen || p.destination_connection_id === chosen)
      : undefined
  const connectionName = connection
    ? connection.source_connection_id === chosen
      ? connection.source_connection_name
      : connection.destination_connection_name
    : null
  const focus = connection ? chosen : null
  // Kept while nothing it is made from changes: the diagram measures its lines again for a new one.
  const lineage = useMemo(
    () => (pipelines ? (focus ? tableLineage(pipelines, focus) : connectionLineage(pipelines)) : null),
    [pipelines, focus],
  )
  const rows = useMemo(() => (pipelines ? pipelinesOf(pipelines, focus) : null), [pipelines, focus])
  // A phone has no cards to choose a connection by: it picks one from a list beside Window.
  const connectionOptions = useMemo(() => {
    const byId = new Map<string, string>()
    for (const p of pipelines ?? []) {
      byId.set(p.source_connection_id, p.source_connection_name ?? 'Unknown connection')
      byId.set(p.destination_connection_id, p.destination_connection_name ?? 'Unknown connection')
    }
    return [
      { value: '', label: 'All connections' },
      ...[...byId].map(([value, label]) => ({ value, label })).sort((a, b) => a.label.localeCompare(b.label)),
    ]
  }, [pipelines])
  // Nothing to draw: on a phone, while loading, after a failed load or with no pipelines. The
  // table is then all there is.
  const noDiagram = phone || listStatus(rows, error) !== null
  const tableShown = noDiagram || view === 'table'
  // "in the last 24 hours", for the help line and the foot.
  const windowLabel = `in the ${WINDOWS.find((w) => w.value === flowWindow)!.label.toLowerCase()}`
  // The figures over the card, for what it shows (one connection's, once one is chosen), counted
  // from the server's rows as the Overview counts its runs.
  const failing = (rows ?? []).filter((p) => standing(p).tone === 'fail')
  const rowsRead = (rows ?? []).reduce((n, p) => n + p.rows, 0)
  const reads = new Set((rows ?? []).map((p) => p.source_connection_id))
  const writes = new Set((rows ?? []).map((p) => p.destination_connection_id))
  const connections = new Set([...reads, ...writes])
  const figure = (n: number) => (rows ? n.toLocaleString('en-US') : '—')
  // Bars until the rows answer; after a failed load the cards say "not loaded" instead.
  const flowLoading = rows === null && !error

  return (
    <div>
      <div className="page-head">
        <div className="titles">
          <h1>Data flow</h1>
          <span className="subtitle">
            Where data moves: from the tables pipelines read, through the pipelines, to the tables they write.
          </span>
        </div>
      </div>
      {error && <ErrorText>{error}</ErrorText>}
      <div className="metric-cards">
        <MetricCell
          label="Pipelines in the window"
          value={figure(rows?.length ?? 0)}
          sub={
            rows
              ? `${count(reads.size, 'source', 'sources')} into ${count(writes.size, 'destination', 'destinations')}`
              : 'not loaded'
          }
          loading={flowLoading}
        />
        <MetricCell
          label="Rows read"
          value={figure(rowsRead)}
          sub={rows ? `by successful runs ${windowLabel}` : 'not loaded'}
          loading={flowLoading}
        />
        <MetricCell
          label="Failing"
          value={figure(failing.length)}
          tone={failing.length ? 'fail' : undefined}
          sub={
            rows ? (
              <FullText text={failing.map((p) => p.name).join(', ')}>
                <span className="cap">{failing.length ? failing.map((p) => p.name).join(', ') : 'none'}</span>
              </FullText>
            ) : (
              'not loaded'
            )
          }
          loading={flowLoading}
        />
        <MetricCell
          label="Connections"
          value={figure(connections.size)}
          sub={
            rows
              ? `${reads.size.toLocaleString('en-US')} read · ${writes.size.toLocaleString('en-US')} written`
              : 'not loaded'
          }
          loading={flowLoading}
        />
      </div>
      {/* One card, as every list is: its choices along the top, the level it shows and the legend
          in its head, the diagram or the table edge to edge, and its totals at the foot. */}
      <section className="list-card" aria-labelledby={headingId}>
        <div className="table-filters">
          <div className="list-lead">
            <RefreshButton what="the data flow" onRefresh={load} />
          </div>
          <div className="list-actions">
            <div className="pager-filter">
              <Segmented
                name="flow-window"
                ariaLabel="Window"
                value={flowWindow}
                options={WINDOWS.map((w) => ({ value: w.value, label: w.label.replace('Last ', '') }))}
                onChange={(v) => set({ window: v === '24h' ? null : v })}
              />
            </div>
            {!phone && (
              <div className="pager-filter list-view">
                <Segmented
                  name="flow-view"
                  ariaLabel="View"
                  value={view}
                  options={[
                    { value: 'diagram', label: 'Diagram' },
                    { value: 'table', label: 'Table' },
                  ]}
                  onChange={(v) => set({ view: v === 'table' ? 'table' : null })}
                />
              </div>
            )}
            {phone && (
              <div className="pager-filter">
                <span>Connection</span>
                <Select
                  ariaLabel="Connection"
                  value={focus ?? ''}
                  options={connectionOptions}
                  onChange={(v) => set({ connection: v || null })}
                />
              </div>
            )}
          </div>
        </div>
        <div className="list-head">
          <div className="crumbs">
            {focus && (
              <>
                <button type="button" className="crumb" onClick={() => show(null)}>
                  All connections
                </button>
                <span className="crumb-sep" aria-hidden="true">
                  /
                </span>
              </>
            )}
            {/* One heading for both levels, so focus sent to it as the level changes stays there.
                Named whole: a visually hidden part read as "Lake : tables…" in Chromium. */}
            <h2
              id={headingId}
              ref={heading}
              tabIndex={-1}
              aria-label={
                focus ? `${connectionName ?? 'Unknown connection'}: tables and pipelines` : undefined
              }
            >
              {focus ? (connectionName ?? 'Unknown connection') : 'All connections'}
            </h2>
          </div>
          {/* The lines it explains are the diagram's. */}
          {!tableShown && (
            <ul className="chart-legend">
              <li>
                <span className="line-swatch" aria-hidden="true" />
                Feeds
              </li>
              <li>
                <span className="line-swatch fail" aria-hidden="true" />
                Last run failed
              </li>
              <li>
                <span className="line-swatch active" aria-hidden="true" />
                Running now
              </li>
            </ul>
          )}
        </div>
        <p className="list-help">
          Rows are those successful runs read {windowLabel}; a full load reads its whole table on every run,
          so its count stays high when nothing changed.
          {/* A table's card takes no focus: from the keyboard, only a pipeline lights its lines. */}
          {!tableShown &&
            (focus
              ? ' Point at a card, or focus a pipeline, to follow its lines.'
              : ' Point at or focus a card to follow its lines; choose a connection for its tables and pipelines.')}
        </p>
        {!tableShown && lineage && lineage.columns[0].length > 0 && (
          <LineageDiagram
            key={focus ?? ''}
            lineage={lineage}
            heads={focus ? ['Tables read', 'Pipelines', 'Tables written'] : ['Read from', 'Written to']}
            onOpenConnection={show}
          />
        )}
        {tableShown && (
          <TableScroll>
            <table className="grid">
              <thead>
                <tr>
                  <th className="grow">Pipeline</th>
                  <th>Reads from</th>
                  <th>Writes to</th>
                  <th>Status</th>
                  <th className="opt-col">Job</th>
                  <th className="num">Successful runs</th>
                  <th className="num">Rows read</th>
                </tr>
              </thead>
              <tbody>
                {(rows ?? []).map((p) => {
                  const s = standing(p)
                  const from = routeEndText({
                    connection: p.source_connection_name ?? 'Unknown connection',
                    place: readsText(p),
                  })
                  const to = routeEndText({
                    connection: p.destination_connection_name ?? 'Unknown connection',
                    place: writesText(p),
                  })
                  return (
                    <tr
                      key={p.id}
                      className="clickable"
                      onClick={(e) => {
                        if (!(e.target as HTMLElement).closest('a')) navigate(`/pipelines/${p.id}`)
                      }}
                    >
                      <td className="grow">
                        <FullText text={p.name}>
                          <Link to={`/pipelines/${p.id}`} className="link cap">
                            {p.name}
                          </Link>
                        </FullText>
                      </td>
                      <td data-label="Reads from">
                        <FullText text={from}>
                          <span className="cap">{from}</span>
                        </FullText>
                      </td>
                      <td data-label="Writes to">
                        <FullText text={to}>
                          <span className="cap">{to}</span>
                        </FullText>
                      </td>
                      <td data-label="Status">
                        <span className={TONE_CLASS[s.tone]}>{s.text}</span>
                      </td>
                      <td className="opt-col" data-label="Job">
                        {p.job ? (
                          canJobs ? (
                            <Link to={`/jobs/${p.job.id}`} className="link">
                              {p.job.name}
                            </Link>
                          ) : (
                            p.job.name
                          )
                        ) : (
                          <span className="muted">—</span>
                        )}
                      </td>
                      <td className="num" data-label="Successful runs">
                        {p.succeeded_runs.toLocaleString('en-US')}
                      </td>
                      <td className="num" data-label="Rows read">
                        {p.rows.toLocaleString('en-US')}
                      </td>
                    </tr>
                  )
                })}
                {listStatus(rows, error) === 'loading' && <SkeletonRows />}
                {listStatus(rows, error) === 'empty' && (
                  <EmptyRow colSpan={7} title="No pipelines yet">
                    Data flow shows what pipelines move once there are some.
                  </EmptyRow>
                )}
              </tbody>
            </table>
          </TableScroll>
        )}
        <div className="list-foot">
          <span>
            {rows
              ? `${count(rows.length, 'pipeline', 'pipelines')} · ${count(rowsRead, 'row', 'rows')} read ${windowLabel}`
              : ''}
          </span>
          {current?.history_from && (
            <span>
              Run history starts {shortWhen(current.history_from)}, besides each pipeline's latest run: rows
              moved before then may be missing.
            </span>
          )}
        </div>
      </section>
    </div>
  )
}
