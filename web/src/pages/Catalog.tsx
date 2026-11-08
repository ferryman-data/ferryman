import { useEffect, useRef, useState, type KeyboardEvent, type ReactNode } from 'react'
import { Link } from 'react-router-dom'
import {
  api,
  type Connection,
  type ConnectorCatalogEntry,
  type DestinationTableInfo,
  type DestinationTables,
  type Pipeline,
} from '../api/client'
import { useCan } from '../auth/permissions'
import ConnectorIcon from '../components/ConnectorIcon'
import EmptyRow from '../components/EmptyRow'
import { connectorName, namespaceLabel } from '../lib/connectors'
import {
  MARK_TEXT,
  approxRows,
  destinationGroups,
  isDataRoutes,
  sizeText,
  tableMark,
  type TableMark,
} from '../lib/destinationCatalog'
import { errorMessage, loadFailed } from '../lib/errors'
import { useErrorSlots } from '../lib/errorSlots'
import { shortWhen, statusLabel } from '../lib/runs'
import { placeText, writesToText } from '../lib/target'

// A request the tree made for a node: what came back, or why it didn't.
interface Load<T> {
  data: T | null
  error: string | null
}

type Selection =
  | { kind: 'connection'; conn: Connection }
  | { kind: 'namespace'; conn: Connection; namespace: string }
  | { kind: 'table'; conn: Connection; namespace: string; table: string }

type Targets = { namespace: string | null; table: string; pipeline: { id: string; name: string } }[]

// Node keys: a NUL can't be in a connection id, a namespace or a table name.
const nsKey = (connId: string, namespace: string) => `${connId}\u0000${namespace}`
const tableKey = (connId: string, namespace: string, table: string) =>
  `${connId}\u0000${namespace}\u0000${table}`
const selectionKey = (s: Selection | null) =>
  s === null
    ? ''
    : s.kind === 'connection'
      ? `c:${s.conn.id}`
      : s.kind === 'namespace'
        ? `n:${nsKey(s.conn.id, s.namespace)}`
        : `t:${tableKey(s.conn.id, s.namespace, s.table)}`

// Where the tree stacks above the details; the same breakpoint as .catalog in index.css.
const NARROW_QUERY = '(max-width: 1023px)'

const MARK_CLASS: Record<Exclude<TableMark, null>, string> = {
  written: 'tag tone-blue',
  'no-pipeline': 'tag tone-magenta',
  dataroute: 'tag',
}

// The Catalog (#214): every destination as it is now, a tree of connections, their namespaces,
// tables and columns, each level read from the destination when it opens. Metadata only, never a
// row. Which pipeline writes a table comes from the control plane, shown only to someone who may
// view pipelines.
export default function Catalog() {
  const can = useCan()
  const [connections, setConnections] = useState<Connection[] | null>(null)
  const [catalog, setCatalog] = useState<ConnectorCatalogEntry[]>([])
  const [error, setErrorFor] = useErrorSlots()
  const [namespaces, setNamespaces] = useState<Record<string, Load<string[]>>>({})
  const [tables, setTables] = useState<Record<string, Load<DestinationTables>>>({})
  const [described, setDescribed] = useState<Record<string, Load<DestinationTableInfo>>>({})
  const [targets, setTargets] = useState<Record<string, Load<Targets>>>({})
  const [expanded, setExpanded] = useState<Set<string>>(new Set())
  const [selected, setSelected] = useState<Selection | null>(null)
  const [onlyOurs, setOnlyOurs] = useState(false)
  const paneRef = useRef<HTMLElement>(null)

  useEffect(() => {
    api
      .listConnections()
      .then((c) => {
        setConnections(c)
        setErrorFor('connections', null)
      })
      .catch((e) => setErrorFor('connections', loadFailed('connections', e)))
    // Product names and namespace words: until it loads, a connector shows by its key.
    api
      .catalogConnectors()
      .then(setCatalog)
      .catch((e) => setErrorFor('catalog', loadFailed('the connector catalog', e)))
  }, [setErrorFor])

  // Each level is read when it opens, and read again after a failure. One already loading isn't
  // asked for twice (its chevron, then its name): an older failure could land on a newer answer.
  const inFlightOrLoaded = (load: Load<unknown> | undefined) => load !== undefined && load.error === null
  const loadNamespaces = (conn: Connection) => {
    if (inFlightOrLoaded(namespaces[conn.id])) return
    setNamespaces((prev) => ({ ...prev, [conn.id]: { data: null, error: null } }))
    api
      .listNamespaces(conn.id, 'destination')
      .then((r) => setNamespaces((prev) => ({ ...prev, [conn.id]: { data: r.namespaces, error: null } })))
      .catch((e) => setNamespaces((prev) => ({ ...prev, [conn.id]: { data: null, error: errorMessage(e) } })))
  }
  const loadTables = (conn: Connection, namespace: string) => {
    const key = nsKey(conn.id, namespace)
    if (inFlightOrLoaded(tables[key])) return
    setTables((prev) => ({ ...prev, [key]: { data: null, error: null } }))
    api
      .listDestinationTables(conn.id, namespace)
      .then((r) => setTables((prev) => ({ ...prev, [key]: { data: r, error: null } })))
      .catch((e) => setTables((prev) => ({ ...prev, [key]: { data: null, error: errorMessage(e) } })))
  }
  const loadTable = (conn: Connection, namespace: string, table: string) => {
    const key = tableKey(conn.id, namespace, table)
    if (inFlightOrLoaded(described[key])) return
    setDescribed((prev) => ({ ...prev, [key]: { data: null, error: null } }))
    api
      .describeDestinationTable(conn.id, namespace, table)
      .then((r) => setDescribed((prev) => ({ ...prev, [key]: { data: r, error: null } })))
      .catch((e) => setDescribed((prev) => ({ ...prev, [key]: { data: null, error: errorMessage(e) } })))
  }
  // What DataRoute writes on a connection's database, from the control plane.
  const loadTargets = (conn: Connection) => {
    if (!can('pipelines:view') || inFlightOrLoaded(targets[conn.id])) return
    setTargets((prev) => ({ ...prev, [conn.id]: { data: null, error: null } }))
    api
      .listTargets(conn.id)
      .then((r) => setTargets((prev) => ({ ...prev, [conn.id]: { data: r.targets, error: null } })))
      .catch((e) => setTargets((prev) => ({ ...prev, [conn.id]: { data: null, error: errorMessage(e) } })))
  }

  const setOpen = (key: string, open: boolean) =>
    setExpanded((prev) => {
      const next = new Set(prev)
      if (open) next.add(key)
      else next.delete(key)
      return next
    })

  // Opening a node reads what is under it; choosing one also opens it.
  const open = (s: Selection) => {
    if (s.kind === 'connection') loadNamespaces(s.conn)
    else if (s.kind === 'namespace') loadTables(s.conn, s.namespace)
    else loadTable(s.conn, s.namespace, s.table)
    setOpen(selectionKey(s), true)
  }
  const toggle = (s: Selection) => {
    if (expanded.has(selectionKey(s))) setOpen(selectionKey(s), false)
    else open(s)
  }
  const choose = (s: Selection) => {
    setSelected(s)
    if (s.kind === 'connection') loadTargets(s.conn)
    open(s)
    // Below 1024px the details sit under the tree: a table chosen there would otherwise show
    // nowhere in sight. A connection or namespace opens in the tree, where the user is.
    if (s.kind === 'table' && window.matchMedia?.(NARROW_QUERY).matches)
      requestAnimationFrame(() => paneRef.current?.scrollIntoView({ block: 'start' }))
  }

  const groups = connections ? destinationGroups(connections, catalog) : null

  return (
    <div>
      <div className="page-head">
        <div className="titles">
          <h1>Catalog</h1>
          <span className="subtitle">
            What each destination holds now: its {nsWords(catalog, groups)}, tables and their columns.
          </span>
        </div>
      </div>
      {error && <p className="error">{error}</p>}
      {groups !== null && groups.length === 0 ? (
        <div className="card">
          <p className="empty-t">No destination connections yet</p>
          <p className="muted small">
            The Catalog shows what each destination holds.{' '}
            {can('connections:create') && <Link to="/connections/new">Add a destination</Link>}
          </p>
        </div>
      ) : (
        <div className="catalog">
          <nav className="card catalog-tree" aria-label="Destinations">
            <label className="toggle-field catalog-filter">
              Only tables DataRoute writes or wrote
              <span className="switch">
                <input
                  type="checkbox"
                  role="switch"
                  aria-label="Only tables DataRoute writes or wrote"
                  checked={onlyOurs}
                  onChange={(e) => setOnlyOurs(e.target.checked)}
                />
                <span className="track" aria-hidden>
                  <span className="knob" />
                </span>
              </span>
            </label>
            {groups === null ? (
              !error && <p className="muted">Loading…</p>
            ) : (
              <div onKeyDown={moveFocus}>
                {groups.map((g) => (
                  <section key={g.connector} className="tree-group" aria-labelledby={`group-${g.connector}`}>
                    <div className="tree-group-name muted small" id={`group-${g.connector}`}>
                      {g.name}
                    </div>
                    <ul className="tree">
                      {g.connections.map((conn) => {
                        const connSel: Selection = { kind: 'connection', conn }
                        const nsLoad = namespaces[conn.id]
                        return (
                          <TreeNode
                            key={conn.id}
                            label={conn.name}
                            icon={<ConnectorIcon connector={conn.connector} />}
                            meta={!conn.usable && <span className="tag restricted-tag">Restricted</span>}
                            expanded={expanded.has(selectionKey(connSel))}
                            selected={selectionKey(selected) === selectionKey(connSel)}
                            // A connection the user may not use is listed, and nothing reads it.
                            onToggle={conn.usable ? () => toggle(connSel) : undefined}
                            // What DataRoute writes there is the control plane's, not read through it.
                            onSelect={() => {
                              if (conn.usable) choose(connSel)
                              else {
                                setSelected(connSel)
                                loadTargets(conn)
                              }
                            }}
                          >
                            <Loaded load={nsLoad} empty={`No ${nsWord(catalog, conn)} it can see`}>
                              {(nsLoad?.data ?? []).map((namespace) => {
                                const nsSel: Selection = { kind: 'namespace', conn, namespace }
                                const tLoad = tables[nsKey(conn.id, namespace)]
                                const shown = (tLoad?.data?.tables ?? []).filter(
                                  (t) => !onlyOurs || isDataRoutes(t),
                                )
                                return (
                                  <TreeNode
                                    key={namespace}
                                    label={namespace}
                                    expanded={expanded.has(selectionKey(nsSel))}
                                    selected={selectionKey(selected) === selectionKey(nsSel)}
                                    onToggle={() => toggle(nsSel)}
                                    onSelect={() => choose(nsSel)}
                                  >
                                    <Loaded
                                      load={tLoad && { data: tLoad.data && shown, error: tLoad.error }}
                                      empty={onlyOurs ? 'No table DataRoute writes or wrote' : 'No tables'}
                                    >
                                      {shown.map((t) => {
                                        const tSel: Selection = {
                                          kind: 'table',
                                          conn,
                                          namespace,
                                          table: t.name,
                                        }
                                        const dLoad = described[tableKey(conn.id, namespace, t.name)]
                                        const mark = tableMark(t, tLoad?.data?.pipelines_shown ?? false)
                                        return (
                                          <TreeNode
                                            key={t.name}
                                            label={t.name}
                                            meta={mark === 'no-pipeline' && <MarkTag mark={mark} />}
                                            expanded={expanded.has(selectionKey(tSel))}
                                            selected={selectionKey(selected) === selectionKey(tSel)}
                                            onToggle={() => toggle(tSel)}
                                            onSelect={() => choose(tSel)}
                                          >
                                            <Loaded
                                              load={
                                                dLoad && {
                                                  data: dLoad.data?.columns ?? null,
                                                  error: dLoad.error,
                                                }
                                              }
                                              empty="No columns"
                                            >
                                              {(dLoad?.data?.columns ?? []).map((c) => (
                                                <li key={c.name} className="tree-leaf">
                                                  <span className="mono">{c.name}</span>{' '}
                                                  <span className="muted small">{c.type}</span>
                                                </li>
                                              ))}
                                            </Loaded>
                                          </TreeNode>
                                        )
                                      })}
                                    </Loaded>
                                    {/* Outside Loaded, so a listing cut short says so even when
                                        nothing in it shows (none found, or all filtered out). */}
                                    {tLoad?.data?.cut && (
                                      <li className="tree-note muted small">
                                        Only the first tables found are listed
                                      </li>
                                    )}
                                  </TreeNode>
                                )
                              })}
                            </Loaded>
                          </TreeNode>
                        )
                      })}
                    </ul>
                  </section>
                ))}
              </div>
            )}
          </nav>
          <section className="card catalog-pane" aria-label="Details" ref={paneRef}>
            <Pane
              selected={selected}
              catalog={catalog}
              namespaces={namespaces}
              tables={tables}
              described={described}
              targets={targets}
              onlyOurs={onlyOurs}
              clearFilter={() => setOnlyOurs(false)}
              choose={choose}
            />
          </section>
        </div>
      )}
    </div>
  )
}

function nsWord(catalog: ConnectorCatalogEntry[], conn: Connection): string {
  return `${(namespaceLabel(catalog, conn.connector) ?? 'Namespace').toLowerCase()}s`
}

// The level above the tables in the destinations' own words ("schemas", "containers"), joined
// when they differ.
function nsWords(catalog: ConnectorCatalogEntry[], groups: { connector: string }[] | null): string {
  const words = [
    ...new Set(
      (groups ?? []).map((g) => `${(namespaceLabel(catalog, g.connector) ?? 'Namespace').toLowerCase()}s`),
    ),
  ]
  return words.length > 0 ? words.join(' or ') : 'schemas'
}

// Up and Down move between the tree's buttons, as in a file tree; Tab still reaches them all.
function moveFocus(e: KeyboardEvent<HTMLDivElement>) {
  if (e.key !== 'ArrowDown' && e.key !== 'ArrowUp') return
  const buttons = [...e.currentTarget.querySelectorAll<HTMLButtonElement>('button.tree-name')]
  const at = buttons.indexOf(document.activeElement as HTMLButtonElement)
  if (at === -1) return
  e.preventDefault()
  buttons[Math.min(buttons.length - 1, Math.max(0, at + (e.key === 'ArrowDown' ? 1 : -1)))]?.focus()
}

function TreeNode({
  label,
  icon,
  meta,
  expanded,
  selected,
  onToggle,
  onSelect,
  children,
}: {
  label: string
  icon?: ReactNode
  meta?: ReactNode
  expanded: boolean
  selected: boolean
  onToggle?: () => void
  onSelect: () => void
  children: ReactNode
}) {
  return (
    <li>
      <div className={selected ? 'tree-row selected' : 'tree-row'}>
        {onToggle ? (
          <button
            type="button"
            className="tree-toggle"
            aria-expanded={expanded}
            aria-label={`${expanded ? 'Close' : 'Open'} ${label}`}
            onClick={onToggle}
          >
            <svg viewBox="0 0 24 24" aria-hidden className={expanded ? 'chevron open' : 'chevron'}>
              <path d="M9 6l6 6-6 6" />
            </svg>
          </button>
        ) : (
          <span className="tree-toggle" aria-hidden />
        )}
        <button
          type="button"
          className="tree-name"
          aria-current={selected ? 'true' : undefined}
          // Choosing a node opens it too, so the name says whether it is open, as its chevron does.
          aria-expanded={onToggle ? expanded : undefined}
          onClick={onSelect}
          onKeyDown={(e) => {
            if (onToggle && e.key === 'ArrowRight' && !expanded) onToggle()
            if (onToggle && e.key === 'ArrowLeft' && expanded) onToggle()
          }}
        >
          {icon}
          <span className="tree-label">{label}</span>
          {meta}
        </button>
      </div>
      {expanded && <ul className="tree">{children}</ul>}
    </li>
  )
}

// What is under an open node: "Loading…" until it answers, its error, or its items.
function Loaded<T>({
  load,
  empty,
  children,
}: {
  load: Load<T[]> | undefined
  empty: string
  children: ReactNode
}) {
  if (!load || (load.data === null && load.error === null))
    return <li className="tree-note muted small">Loading…</li>
  if (load.error)
    return (
      <li className="tree-note error small" role="alert">
        {load.error}
      </li>
    )
  if (load.data?.length === 0) return <li className="tree-note muted small">{empty}</li>
  return <>{children}</>
}

function MarkTag({ mark }: { mark: Exclude<TableMark, null> }) {
  return <span className={MARK_CLASS[mark]}>{MARK_TEXT[mark]}</span>
}

function Pane({
  selected,
  catalog,
  namespaces,
  tables,
  described,
  targets,
  onlyOurs,
  clearFilter,
  choose,
}: {
  selected: Selection | null
  catalog: ConnectorCatalogEntry[]
  namespaces: Record<string, Load<string[]>>
  tables: Record<string, Load<DestinationTables>>
  described: Record<string, Load<DestinationTableInfo>>
  targets: Record<string, Load<Targets>>
  onlyOurs: boolean
  clearFilter: () => void
  choose: (s: Selection) => void
}) {
  const can = useCan()
  if (selected === null)
    return (
      <>
        <h2>Choose a destination</h2>
        <p className="muted">
          Open a destination on the left to see its {nsWords(catalog, null)}, then a table to see its columns.
        </p>
      </>
    )
  const { conn } = selected
  const separator = catalog.find((c) => c.name === conn.connector)?.namespace?.separator ?? '.'

  if (selected.kind === 'connection') {
    const nsLoad = namespaces[conn.id]
    const written = targets[conn.id]
    return (
      <>
        <h2>{conn.name}</h2>
        <dl className="kv">
          <div>
            <dt>Connector</dt>
            <dd>{connectorName(catalog, conn.connector)}</dd>
          </div>
          {conn.server && (
            <div>
              <dt>Server</dt>
              <dd className="mono">{conn.server}</dd>
            </div>
          )}
          {conn.usable && (
            <div>
              <dt>{namespaceLabel(catalog, conn.connector) ?? 'Namespace'}s</dt>
              <dd>{nsLoad?.data ? nsLoad.data.length : nsLoad?.error ? '—' : 'Loading…'}</dd>
            </div>
          )}
        </dl>
        {!conn.usable && (
          <p className="muted">You don't have access to this connection, so its tables aren't read.</p>
        )}
        {nsLoad?.error && <p className="error">{nsLoad.error}</p>}
        {can('pipelines:view') && (
          <>
            <h2 className="label">Tables DataRoute writes here</h2>
            {written?.error && <p className="error">{written.error}</p>}
            <div className="table-scroll">
              <table className="grid">
                <thead>
                  <tr>
                    <th className="grow">Table</th>
                    <th>Pipeline</th>
                  </tr>
                </thead>
                <tbody>
                  {!written?.data && !written?.error && (
                    <tr>
                      <td colSpan={2} className="muted">
                        Loading…
                      </td>
                    </tr>
                  )}
                  {written?.data?.length === 0 && (
                    <EmptyRow colSpan={2} title="No pipeline writes here">
                      A pipeline that writes to this database shows here.
                    </EmptyRow>
                  )}
                  {written?.data?.map((t) => (
                    <tr key={t.pipeline.id}>
                      <td className="grow mono" data-label="Table">
                        {placeText(t.namespace, t.table, separator)}
                      </td>
                      <td data-label="Pipeline">
                        <Link to={`/pipelines/${t.pipeline.id}`}>{t.pipeline.name}</Link>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </>
        )}
      </>
    )
  }

  if (selected.kind === 'namespace') {
    const tLoad = tables[nsKey(conn.id, selected.namespace)]
    const all = tLoad?.data?.tables ?? []
    const shown = all.filter((t) => !onlyOurs || isDataRoutes(t))
    const pipelinesShown = tLoad?.data?.pipelines_shown ?? false
    return (
      <>
        <h2>{selected.namespace}</h2>
        <p className="muted small">
          {namespaceLabel(catalog, conn.connector) ?? 'Namespace'} on {conn.name}. Row counts are the
          database's own estimates.
        </p>
        {tLoad?.error && <p className="error">{tLoad.error}</p>}
        {tLoad?.data?.cut && (
          <p className="muted small" role="status">
            The container holds more files than are listed: only the tables among the first files found show.
          </p>
        )}
        <div className="table-scroll">
          <table className="grid">
            <thead>
              <tr>
                <th className="grow">Table</th>
                <th>DataRoute</th>
                {pipelinesShown && <th>Pipeline</th>}
                <th className="num">Rows</th>
              </tr>
            </thead>
            <tbody>
              {!tLoad?.data && !tLoad?.error && (
                <tr>
                  <td colSpan={4} className="muted">
                    Loading…
                  </td>
                </tr>
              )}
              {tLoad?.data && shown.length === 0 && (
                <EmptyRow
                  colSpan={4}
                  title={all.length === 0 ? 'No tables' : 'No table DataRoute writes or wrote'}
                  clear={all.length > 0 ? { label: 'Show every table', onClick: clearFilter } : undefined}
                />
              )}
              {shown.map((t) => {
                const mark = tableMark(t, pipelinesShown)
                return (
                  <tr key={t.name}>
                    <td className="grow" data-label="Table">
                      <button
                        type="button"
                        className="link mono"
                        onClick={() =>
                          choose({ kind: 'table', conn, namespace: selected.namespace, table: t.name })
                        }
                      >
                        {t.name}
                      </button>
                    </td>
                    <td data-label="DataRoute">
                      {mark && mark !== 'written' ? <MarkTag mark={mark} /> : '—'}
                    </td>
                    {pipelinesShown && (
                      <td data-label="Pipeline">
                        {t.pipeline ? <Link to={`/pipelines/${t.pipeline.id}`}>{t.pipeline.name}</Link> : '—'}
                      </td>
                    )}
                    <td className="num" data-label="Rows">
                      {approxRows(t.rows)}
                    </td>
                  </tr>
                )
              })}
            </tbody>
          </table>
        </div>
      </>
    )
  }

  const dLoad = described[tableKey(conn.id, selected.namespace, selected.table)]
  const info = dLoad?.data
  return (
    <>
      <h2 className="mono">{placeText(selected.namespace, selected.table, separator)}</h2>
      {dLoad?.error && <p className="error">{dLoad.error}</p>}
      {!info && !dLoad?.error && <p className="muted">Loading…</p>}
      {info && (
        <>
          <dl className="kv">
            <div>
              <dt>Rows</dt>
              <dd>
                {info.rows === null ? 'Not known' : `${approxRows(info.rows)} (the database's estimate)`}
              </dd>
            </div>
            {info.bytes !== null && (
              <div>
                <dt>Size</dt>
                <dd>{sizeText(info.bytes)}</dd>
              </div>
            )}
            {info.pipelines_shown && (
              <div>
                <dt>Pipeline</dt>
                <dd>
                  {info.pipeline ? (
                    <Link to={`/pipelines/${info.pipeline.id}`}>{info.pipeline.name}</Link>
                  ) : info.dataroute ? (
                    <>
                      <MarkTag mark="no-pipeline" />{' '}
                      <span className="muted small">
                        Kept when its pipeline was deleted, or made by one elsewhere.
                      </span>
                    </>
                  ) : (
                    '—'
                  )}
                </dd>
              </div>
            )}
            {!info.pipelines_shown && info.dataroute && (
              <div>
                <dt>DataRoute</dt>
                <dd>
                  <MarkTag mark="dataroute" />
                </dd>
              </div>
            )}
          </dl>
          {/* Keyed: another table's pipeline starts afresh, and a slower answer for the last
              one can't land on it. */}
          {info.pipeline && <PipelineFacts key={info.pipeline.id} id={info.pipeline.id} />}
          <h2 className="label">Columns</h2>
          <div className="table-scroll">
            <table className="grid col-table">
              <thead>
                <tr>
                  <th className="grow">Column</th>
                  <th>Type</th>
                  <th className="center">Allow nulls</th>
                </tr>
              </thead>
              <tbody>
                {info.columns.map((c) => (
                  <tr key={c.name}>
                    <td className="grow mono">
                      {c.name} {info.key.includes(c.name) && <span className="tag accent">Key</span>}
                    </td>
                    <td className="mono muted">{c.type}</td>
                    <td className="center">
                      {c.nullable ? (
                        <svg className="check-icon" viewBox="0 0 24 24" role="img" aria-label="Yes">
                          <path d="M5 12.5l4.5 4.5L19 7.5" />
                        </svg>
                      ) : (
                        <span className="visually-hidden">No</span>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {info.key.length === 0 && (
            <p className="muted small">
              The table has no primary key of its own; its pipeline's key is DataRoute's.
            </p>
          )}
        </>
      )}
    </>
  )
}

// Where the pipeline writing a table reads, and how its last run went.
function PipelineFacts({ id }: { id: string }) {
  const [pipeline, setPipeline] = useState<Pipeline | null>(null)
  const [error, setError] = useState<string | null>(null)
  useEffect(() => {
    api
      .getPipeline(id)
      .then(setPipeline)
      .catch((e) => setError(loadFailed('the pipeline', e)))
  }, [id])
  if (error) return <p className="error">{error}</p>
  if (!pipeline) return null
  return (
    <dl className="kv">
      <div>
        <dt>Reads from</dt>
        <dd>
          {pipeline.source_connection_name ?? '—'} ·{' '}
          <span className="mono">
            {pipeline.reads_from ? writesToText(pipeline.reads_from) : pipeline.stream}
          </span>
        </dd>
      </div>
      <div>
        <dt>Last run</dt>
        <dd>
          {pipeline.last_run
            ? `${statusLabel(pipeline.last_run.status)} · ${shortWhen(pipeline.last_run.completed_at ?? pipeline.last_run.queued_at)}`
            : 'Never run'}
        </dd>
      </div>
    </dl>
  )
}
