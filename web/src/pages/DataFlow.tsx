import { useEffect, useMemo, useRef, useState } from 'react'
import { Link, useNavigate, useSearchParams } from 'react-router-dom'
import { api, type DataFlow as Flow, type FlowWindow } from '../api/client'
import EmptyRow from '../components/EmptyRow'
import LineageDiagram from '../components/LineageDiagram'
import Select from '../components/Select'
import { FullText } from '../components/Tooltip'
import {
  connectionLineage,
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

// Below this the diagram's columns of cards can't sit side by side; the table shows instead. The
// same breakpoint as the list tables' cards.
const PHONE_QUERY = '(max-width: 640px)'

const isWindow = (v: string | null): v is FlowWindow => WINDOWS.some((w) => w.value === v)

// Data flow (#212): how data moves from the tables pipelines read, through the pipelines, to the
// tables they write, a lineage diagram with the rows moved in the window on its cards. First
// connection to connection; a connection chosen shows its tables and pipelines.
export default function DataFlow() {
  const navigate = useNavigate()
  const [params, setParams] = useSearchParams()
  const flowWindow = isWindow(params.get('window')) ? (params.get('window') as FlowWindow) : '24h'
  const chosen = params.get('connection')
  const [flow, setFlow] = useState<Flow | null>(null)
  const [refresh, setRefresh] = useState(0)
  const [error, setErrorFor] = useErrorSlots()
  const beginRequest = useLatestRequest()
  const phone = useMatches(PHONE_QUERY)
  const heading = useRef<HTMLHeadingElement>(null)

  useEffect(() => {
    const isCurrent = beginRequest()
    api
      .dataFlow(flowWindow)
      .then((f) => {
        if (!isCurrent()) return
        setFlow(f)
        setErrorFor('flow', null)
      })
      .catch((e) => {
        if (isCurrent()) setErrorFor('flow', loadFailed('the data flow', e))
      })
  }, [flowWindow, refresh, beginRequest, setErrorFor])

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
    () => setRefresh((n) => n + 1),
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
  // table is then all there is, and stays open.
  const noDiagram = phone || listStatus(rows, error) !== null
  // Whether the user opened the table themselves. It was only ever forced: opened to read
  // numbers, it closed when a change of window loaded and the forcing ended.
  const [tableOpen, setTableOpen] = useState(false)
  const tableShown = noDiagram || tableOpen
  // "in the last 24 hours", for the legend and the note.
  const windowLabel = `in the ${WINDOWS.find((w) => w.value === flowWindow)!.label.toLowerCase()}`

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
      {/* The diagram's card, its filters along the top as a list card's are. */}
      <div className="list-card">
        <div className="table-filters">
          <div className="pager-filter">
            <span>Window</span>
            <Select
              ariaLabel="Window"
              value={flowWindow}
              options={WINDOWS}
              onChange={(v) => set({ window: v === '24h' ? null : v })}
            />
          </div>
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
        <section className="chart-card card-body">
          <div className="chart-head">
            <h2 className="chart-title" ref={heading} tabIndex={-1}>
              {focus ? `${connectionName ?? 'Unknown connection'}: tables and pipelines` : 'Connections'}
            </h2>
            {/* The lines it explains are the diagram's. */}
            {!phone && (
              <ul className="chart-legend">
                <li>
                  <span className="line-swatch" aria-hidden="true" />
                  Feeds
                </li>
                <li>
                  <span className="line-swatch fail" aria-hidden="true" />
                  Last run failed
                </li>
              </ul>
            )}
          </div>
          {focus && (
            <p className="flow-back">
              <button type="button" className="link back" onClick={() => show(null)}>
                <svg viewBox="0 0 24 24" aria-hidden="true">
                  <path
                    d="M14.5 6 8.5 12l6 6"
                    fill="none"
                    stroke="currentColor"
                    strokeWidth="1.5"
                    strokeLinecap="round"
                    strokeLinejoin="round"
                  />
                </svg>
                All connections
              </button>
            </p>
          )}
          <p className="chart-note">
            Rows are those successful runs read {windowLabel}. A full load reads its whole table on every run,
            so its count stays high when nothing changed.
            {/* A table's card takes no focus: from the keyboard, only a pipeline lights its lines. */}
            {!phone &&
              (focus
                ? ' Point at a card, or focus a pipeline, to follow its lines.'
                : ' Point at or focus a card to follow its lines. Choose a connection to see its tables and pipelines.')}
            {current?.history_from &&
              ` Run history starts ${shortWhen(current.history_from)}, besides each pipeline's latest run: rows moved before then may be missing.`}
          </p>
          {lineage &&
            lineage.columns[0].length > 0 &&
            (phone ? (
              <p className="muted">The diagram needs a wider screen: every number is in the table below.</p>
            ) : (
              <LineageDiagram
                key={focus ?? ''}
                lineage={lineage}
                heads={focus ? ['Tables read', 'Pipelines', 'Tables written'] : ['Read from', 'Written to']}
                onOpenConnection={show}
              />
            ))}
          <details
            className="chart-table"
            open={tableShown}
            onToggle={(e) => {
              // Also fired for a change this page made: only one that differs from what was
              // rendered is the user's.
              const details = e.currentTarget
              if (details.open === tableShown) return
              if (noDiagram) details.open = true
              else setTableOpen(details.open)
            }}
          >
            <summary>View as table</summary>
            <div className="table-scroll">
              <table className="grid">
                <thead>
                  <tr>
                    <th className="grow">Pipeline</th>
                    <th>Reads from</th>
                    <th>Writes to</th>
                    <th>Status</th>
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
                    <EmptyRow colSpan={6} title="No pipelines yet">
                      Data flow shows what pipelines move once there are some.
                    </EmptyRow>
                  )}
                </tbody>
              </table>
            </div>
          </details>
        </section>
      </div>
    </div>
  )
}
