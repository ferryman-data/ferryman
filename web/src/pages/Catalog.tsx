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
  isFerrymans,
  sizeText,
  tableMark,
  type TableMark,
} from '../lib/destinationCatalog'
import { errorMessage, loadFailed } from '../lib/errors'
import { useErrorSlots } from '../lib/errorSlots'
import { shortWhen, statusLabel } from '../lib/runs'
import { placeText, writesToText } from '../lib/target'
import ErrorText from '../components/ErrorText'
import { RestartIcon } from '../components/ActionIcons'
import Tooltip from '../components/Tooltip'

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
const NARROW_QUERY = '(width < 1024px)'

const MARK_CLASS: Record<Exclude<TableMark, null>, string> = {
  written: 'tag tone-blue',
  'no-pipeline': 'tag tone-magenta',
  ferryman: 'tag',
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
  // Narrows the tables already read, by name (#289); what it finds past a cut listing is asked
  // of the server, by the start of the name.
  const [nameFilter, setNameFilter] = useState('')
  const [searches, setSearches] = useState<Record<string, { busy: boolean; error: string | null }>>({})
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
  // A level being read is never asked for again, by a refresh either: two answers for one level
  // could land in either order, and the older one, or its failure, replace the newer.
  const inFlight = (load: Load<unknown> | undefined) =>
    load !== undefined && load.data === null && load.error === null
  const skip = (load: Load<unknown> | undefined, again: boolean) =>
    inFlight(load) || (!again && inFlightOrLoaded(load))
  const loadNamespaces = (conn: Connection, again = false) => {
    if (skip(namespaces[conn.id], again)) return
    setNamespaces((prev) => ({ ...prev, [conn.id]: { data: null, error: null } }))
    api
      .listNamespaces(conn.id, 'destination')
      .then((r) => setNamespaces((prev) => ({ ...prev, [conn.id]: { data: r.namespaces, error: null } })))
      .catch((e) => setNamespaces((prev) => ({ ...prev, [conn.id]: { data: null, error: errorMessage(e) } })))
  }
  const loadTables = (conn: Connection, namespace: string, again = false) => {
    const key = nsKey(conn.id, namespace)
    // Nor while a search of it is out: its answer is added to the listing it was asked about,
    // and would be dropped by a reload under way, or put a table back into a newer listing.
    if (skip(tables[key], again) || searches[key]?.busy) return
    setTables((prev) => ({ ...prev, [key]: { data: null, error: null } }))
    api
      .listDestinationTables(conn.id, namespace)
      .then((r) => setTables((prev) => ({ ...prev, [key]: { data: r, error: null } })))
      .catch((e) => setTables((prev) => ({ ...prev, [key]: { data: null, error: errorMessage(e) } })))
  }
  const loadTable = (conn: Connection, namespace: string, table: string, again = false) => {
    const key = tableKey(conn.id, namespace, table)
    if (skip(described[key], again)) return
    setDescribed((prev) => ({ ...prev, [key]: { data: null, error: null } }))
    api
      .describeDestinationTable(conn.id, namespace, table)
      .then((r) => setDescribed((prev) => ({ ...prev, [key]: { data: r, error: null } })))
      .catch((e) => setDescribed((prev) => ({ ...prev, [key]: { data: null, error: errorMessage(e) } })))
  }
  // What Ferryman writes on a connection's database, from the control plane.
  const loadTargets = (conn: Connection, again = false) => {
    if (!can('pipelines:view') || skip(targets[conn.id], again)) return
    setTargets((prev) => ({ ...prev, [conn.id]: { data: null, error: null } }))
    api
      .listTargets(conn.id)
      .then((r) => setTargets((prev) => ({ ...prev, [conn.id]: { data: r.targets, error: null } })))
      .catch((e) => setTargets((prev) => ({ ...prev, [conn.id]: { data: null, error: errorMessage(e) } })))
  }

  // Reads the chosen level again: a table a run just made showed only after a reload of the
  // page, which also lost the open tree.
  const refresh = (s: Selection) => {
    if (s.kind === 'connection') {
      if (s.conn.usable) loadNamespaces(s.conn, true)
      loadTargets(s.conn, true)
    } else if (s.kind === 'namespace') loadTables(s.conn, s.namespace, true)
    else loadTable(s.conn, s.namespace, s.table, true)
  }
  // A listing cut short holds only the tables among the first files found. The ones whose name
  // starts with what was typed are asked for and added to it.
  const searchPast = (conn: Connection, namespace: string, prefix: string) => {
    const key = nsKey(conn.id, namespace)
    if (inFlight(tables[key]) || searches[key]?.busy) return
    setSearches((prev) => ({ ...prev, [key]: { busy: true, error: null } }))
    api
      .listDestinationTables(conn.id, namespace, prefix)
      .then((found) => {
        setTables((prev) => {
          const had = prev[key]?.data
          if (!had) return prev
          const names = new Set(had.tables.map((t) => t.name))
          const added = found.tables.filter((t) => !names.has(t.name))
          const merged = [...had.tables, ...added].sort((a, b) =>
            a.name < b.name ? -1 : a.name > b.name ? 1 : 0,
          )
          return { ...prev, [key]: { data: { ...had, tables: merged }, error: null } }
        })
        setSearches((prev) => ({ ...prev, [key]: { busy: false, error: null } }))
      })
      .catch((e) => setSearches((prev) => ({ ...prev, [key]: { busy: false, error: errorMessage(e) } })))
  }
  const named = (t: { name: string }) => t.name.toLowerCase().includes(nameFilter.trim().toLowerCase())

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
    // A table is a leaf: there is nothing under it to open.
    if (s.kind !== 'table') setOpen(selectionKey(s), true)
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
      {error && <ErrorText>{error}</ErrorText>}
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
              Only tables Ferryman writes or wrote
              <span className="switch">
                <input
                  type="checkbox"
                  role="switch"
                  aria-label="Only tables Ferryman writes or wrote"
                  checked={onlyOurs}
                  onChange={(e) => setOnlyOurs(e.target.checked)}
                />
                <span className="track" aria-hidden>
                  <span className="knob" />
                </span>
              </span>
            </label>
            <label className="catalog-search">
              Table name contains
              <input
                type="search"
                value={nameFilter}
                maxLength={255}
                spellCheck={false}
                onChange={(e) => setNameFilter(e.target.value)}
              />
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
                            // What Ferryman writes there is the control plane's, not read through it.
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
                                  (t) => (!onlyOurs || isFerrymans(t)) && named(t),
                                )
                                const search = searches[nsKey(conn.id, namespace)]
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
                                      empty={
                                        nameFilter.trim()
                                          ? 'No table with that in its name'
                                          : onlyOurs
                                            ? 'No table Ferryman writes or wrote'
                                            : 'No tables'
                                      }
                                    >
                                      {shown.map((t) => {
                                        const tSel: Selection = {
                                          kind: 'table',
                                          conn,
                                          namespace,
                                          table: t.name,
                                        }
                                        const mark = tableMark(t, tLoad?.data?.pipelines_shown ?? false)
                                        // A leaf: its columns are in the details, not the tree.
                                        return (
                                          <TreeNode
                                            key={t.name}
                                            label={t.name}
                                            meta={mark === 'no-pipeline' && <MarkTag mark={mark} />}
                                            expanded={false}
                                            selected={selectionKey(selected) === selectionKey(tSel)}
                                            onSelect={() => choose(tSel)}
                                          />
                                        )
                                      })}
                                    </Loaded>
                                    {/* Outside Loaded, so a listing cut short says so even when
                                        nothing in it shows (none found, or all filtered out). */}
                                    {tLoad?.data?.cut && (
                                      <li className="tree-note muted small">
                                        Only the first tables found are listed.{' '}
                                        {nameFilter.trim() ? (
                                          <button
                                            type="button"
                                            className="link"
                                            disabled={search?.busy}
                                            onClick={() => searchPast(conn, namespace, nameFilter.trim())}
                                          >
                                            {search?.busy
                                              ? 'Searching…'
                                              : `Search all of ${namespace} for names starting with “${nameFilter.trim()}”`}
                                          </button>
                                        ) : (
                                          'Type the start of a name above to search the rest.'
                                        )}
                                      </li>
                                    )}
                                    {search?.error && (
                                      <li className="tree-note error small" role="alert">
                                        {search.error}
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
              nameFilter={nameFilter.trim().toLowerCase()}
              clearFilter={() => {
                setOnlyOurs(false)
                setNameFilter('')
              }}
              choose={choose}
              refresh={refresh}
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
  children?: ReactNode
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

// The chosen level's name, and a button that reads it again.
function PaneHead({ title, mono, onRefresh }: { title: string; mono?: boolean; onRefresh: () => void }) {
  return (
    <div className="pane-head">
      <h2 className={mono ? 'mono' : undefined}>{title}</h2>
      <Tooltip text="Refresh">
        <button type="button" className="btn-icon" aria-label={`Refresh ${title}`} onClick={onRefresh}>
          <RestartIcon />
        </button>
      </Tooltip>
    </div>
  )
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
  nameFilter,
  clearFilter,
  choose,
  refresh,
}: {
  selected: Selection | null
  catalog: ConnectorCatalogEntry[]
  namespaces: Record<string, Load<string[]>>
  tables: Record<string, Load<DestinationTables>>
  described: Record<string, Load<DestinationTableInfo>>
  targets: Record<string, Load<Targets>>
  onlyOurs: boolean
  nameFilter: string
  clearFilter: () => void
  choose: (s: Selection) => void
  refresh: (s: Selection) => void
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
        <PaneHead title={conn.name} onRefresh={() => refresh(selected)} />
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
        {nsLoad?.error && <ErrorText>{nsLoad.error}</ErrorText>}
        {can('pipelines:view') && (
          <>
            <h2 className="label">Tables Ferryman writes here</h2>
            {written?.error && <ErrorText>{written.error}</ErrorText>}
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
    const shown = all.filter(
      (t) => (!onlyOurs || isFerrymans(t)) && t.name.toLowerCase().includes(nameFilter),
    )
    const pipelinesShown = tLoad?.data?.pipelines_shown ?? false
    return (
      <>
        <PaneHead title={selected.namespace} onRefresh={() => refresh(selected)} />
        <p className="muted small">
          {namespaceLabel(catalog, conn.connector) ?? 'Namespace'} on {conn.name}. Row counts are the
          database's own estimates.
        </p>
        {tLoad?.error && <ErrorText>{tLoad.error}</ErrorText>}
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
                <th>Ferryman</th>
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
                  title={
                    all.length === 0
                      ? 'No tables'
                      : nameFilter
                        ? 'No table with that in its name'
                        : 'No table Ferryman writes or wrote'
                  }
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
                    <td data-label="Ferryman">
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
      <PaneHead
        title={placeText(selected.namespace, selected.table, separator)}
        mono
        onRefresh={() => refresh(selected)}
      />
      {dLoad?.error && <ErrorText>{dLoad.error}</ErrorText>}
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
                  ) : info.ferryman ? (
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
            {!info.pipelines_shown && info.ferryman && (
              <div>
                <dt>Ferryman</dt>
                <dd>
                  <MarkTag mark="ferryman" />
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
              The table has no primary key of its own; its pipeline's key is Ferryman's.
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
  if (error) return <ErrorText>{error}</ErrorText>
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
