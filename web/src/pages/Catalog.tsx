import { useEffect, useRef, useState, type KeyboardEvent, type ReactNode, type RefObject } from 'react'
import { Link } from 'react-router-dom'
import {
  api,
  type Connection,
  type ConnectorCatalogEntry,
  type DestinationTableInfo,
  type Pipeline,
  type SchemaChangePage,
} from '../api/client'
import { useCan } from '../auth/permissions'
import ConnectorIcon from '../components/ConnectorIcon'
import EmptyRow from '../components/EmptyRow'
import Figure from '../components/Figure'
import { connectorName, namespaceLabel } from '../lib/connectors'
import {
  approxRows,
  destinationGroups,
  sizeText,
  targetsByNamespace,
  type Target,
} from '../lib/destinationCatalog'
import { errorMessage, loadFailed } from '../lib/errors'
import { listStatus } from '../lib/listState'
import { useErrorSlots } from '../lib/errorSlots'
import { shortWhen, statusClass, statusLabel } from '../lib/runs'
import { placeText, writesToText } from '../lib/target'
import { leaving } from '../lib/useLeave'
import ErrorText from '../components/ErrorText'
import { RefreshIcon, SearchIcon } from '../components/ActionIcons'
import Tooltip from '../components/Tooltip'
import { SkeletonBlock, SkeletonRows } from '../components/Skeleton'
import ListFoot from '../components/ListFoot'
import SchemaChangeTable from '../components/SchemaChangeTable'
import TableScroll from '../components/TableScroll'

// A request the tree made for a node: what came back, or why it didn't.
interface Load<T> {
  data: T | null
  error: string | null
  // Asked and not yet answered. A level read again keeps what it showed until the answer lands.
  asking?: boolean
}

type Selection =
  | { kind: 'connection'; conn: Connection }
  | { kind: 'namespace'; conn: Connection; namespace: string }
  | { kind: 'table'; conn: Connection; namespace: string; table: string }

type Targets = Target[]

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

// How many of a table's schema changes its pane lists: its latest. The whole history, paged, is on
// its pipeline's page.
const LATEST_CHANGES = 10

// Where the tree stacks above the details; the same breakpoint as .catalog in index.css.
const NARROW_QUERY = '(width < 1024px)'

// The Catalog (#214, #449): the tables Ferryman's pipelines write, a tree of destination
// connections, the namespaces their pipelines write in and those tables, from the control plane;
// a table's columns, key and figures are read from the destination when it is chosen. Metadata
// only, never a row.
export default function Catalog() {
  const can = useCan()
  const [connections, setConnections] = useState<Connection[] | null>(null)
  const [catalog, setCatalog] = useState<ConnectorCatalogEntry[]>([])
  const [error, setErrorFor] = useErrorSlots()
  const [described, setDescribed] = useState<Record<string, Load<DestinationTableInfo>>>({})
  const [targets, setTargets] = useState<Record<string, Load<Targets>>>({})
  const [expanded, setExpanded] = useState<Set<string>>(new Set())
  const [selected, setSelected] = useState<Selection | null>(null)
  // Narrows the tables in the tree and the pane, by name (#289).
  const [nameFilter, setNameFilter] = useState('')
  const paneRef = useRef<HTMLElement>(null)
  const paneHeading = useRef<HTMLHeadingElement>(null)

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
  const inFlight = (load: Load<unknown> | undefined) => load?.asking === true
  const skip = (load: Load<unknown> | undefined, again: boolean) =>
    inFlight(load) || (!again && inFlightOrLoaded(load))
  const loadTable = (conn: Connection, namespace: string, table: string, again = false) => {
    const key = tableKey(conn.id, namespace, table)
    if (skip(described[key], again)) return
    setDescribed((prev) => ({ ...prev, [key]: { data: prev[key]?.data ?? null, error: null, asking: true } }))
    api
      .describeDestinationTable(conn.id, namespace, table)
      .then((r) => setDescribed((prev) => ({ ...prev, [key]: { data: r, error: null } })))
      .catch((e) => setDescribed((prev) => ({ ...prev, [key]: { data: null, error: errorMessage(e) } })))
  }
  // What Ferryman writes on a connection's database, from the control plane: the tree under it.
  const loadTargets = (conn: Connection, again = false) => {
    if (skip(targets[conn.id], again)) return
    setTargets((prev) => ({
      ...prev,
      [conn.id]: { data: prev[conn.id]?.data ?? null, error: null, asking: true },
    }))
    api
      .listTargets(conn.id)
      .then((r) => setTargets((prev) => ({ ...prev, [conn.id]: { data: r.targets, error: null } })))
      .catch((e) => setTargets((prev) => ({ ...prev, [conn.id]: { data: null, error: errorMessage(e) } })))
  }

  // Reads the chosen level again: a connection's or namespace's tables (a pipeline made since), or
  // a table's columns, key and figures, which change with every run.
  const refresh = (s: Selection) => {
    if (s.kind === 'table') loadTable(s.conn, s.namespace, s.table, true)
    else loadTargets(s.conn, true)
  }
  const named = (t: Target) => t.table.toLowerCase().includes(nameFilter.trim().toLowerCase())

  const setOpen = (key: string, open: boolean) =>
    setExpanded((prev) => {
      const next = new Set(prev)
      if (open) next.add(key)
      else next.delete(key)
      return next
    })

  // Opening a node reads what is under it; choosing one also opens it.
  const open = (s: Selection) => {
    if (s.kind === 'connection') loadTargets(s.conn)
    // A namespace's tables came with its connection's.
    else if (s.kind === 'table') loadTable(s.conn, s.namespace, s.table)
    // A table is a leaf: there is nothing under it to open.
    if (s.kind !== 'table') setOpen(selectionKey(s), true)
  }
  const toggle = (s: Selection) => {
    if (expanded.has(selectionKey(s))) setOpen(selectionKey(s), false)
    else open(s)
  }
  const choose = (s: Selection) => {
    setSelected(s)
    open(s)
    // Below 1024px the details sit under the tree: a table chosen there would otherwise show
    // nowhere in sight. A connection or namespace opens in the tree, where the user is.
    if (s.kind === 'table' && window.matchMedia?.(NARROW_QUERY).matches)
      requestAnimationFrame(() => paneRef.current?.scrollIntoView({ block: 'start' }))
  }
  // Chosen from the pane itself (a breadcrumb, a table's name): the control pressed goes with the
  // level it was on, so focus moves to the new level's heading, as Data flow's does.
  const chooseInPane = (s: Selection) => {
    choose(s)
    requestAnimationFrame(() => paneHeading.current?.focus())
  }

  const groups = connections ? destinationGroups(connections, catalog) : null

  return (
    <div>
      <div className="page-head">
        <div className="titles">
          <h1>Catalog</h1>
          <span className="subtitle">
            The tables your pipelines write, by destination and {nsWord(catalog, groups)}. Open one for its
            columns, key and size, read from the destination.
          </span>
        </div>
      </div>
      {error && <ErrorText>{error}</ErrorText>}
      {groups !== null && groups.length === 0 ? (
        <div className="card">
          <p className="empty-t">No destination connections yet</p>
          <p className="muted small">
            The Catalog shows the tables your pipelines write.{' '}
            {can('connections:create') && <Link to="/connections/new">Add a destination</Link>}
          </p>
        </div>
      ) : (
        <div className="catalog">
          <nav className="list-card catalog-tree" aria-label="Destinations">
            {/* The tree's toolbar: what narrows it, over the tree. */}
            <div className="catalog-tools">
              <label className="catalog-search">
                Table name contains
                <span className="search-box">
                  <SearchIcon />
                  <input
                    type="search"
                    value={nameFilter}
                    maxLength={255}
                    spellCheck={false}
                    onChange={(e) => setNameFilter(e.target.value)}
                  />
                </span>
              </label>
            </div>
            {groups === null ? (
              !error && (
                <div className="catalog-tree-body">
                  <SkeletonBlock lines={4} />
                </div>
              )
            ) : (
              <div className="catalog-tree-body" onKeyDown={moveFocus}>
                {groups.map((g) => (
                  <section key={g.connector} className="tree-group" aria-labelledby={`group-${g.connector}`}>
                    <div className="tree-group-name muted small" id={`group-${g.connector}`}>
                      {g.name}
                    </div>
                    <ul className="tree">
                      {g.connections.map((conn) => {
                        const connSel: Selection = { kind: 'connection', conn }
                        const tLoad = targets[conn.id]
                        const byNamespace = targetsByNamespace(tLoad?.data ?? [])
                        return (
                          <TreeNode
                            key={conn.id}
                            label={conn.name}
                            icon={<ConnectorIcon connector={conn.connector} />}
                            meta={!conn.usable && <span className="tag word restricted-tag">Restricted</span>}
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
                            <Loaded
                              load={tLoad && { data: tLoad.data && byNamespace, error: tLoad.error }}
                              empty="No pipeline writes here"
                            >
                              {byNamespace.map(({ namespace, tables }) => {
                                const nsSel: Selection = { kind: 'namespace', conn, namespace }
                                const shown = tables.filter(named)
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
                                      load={{ data: shown, error: null }}
                                      empty="No table with that in its name"
                                    >
                                      {shown.map((t) => {
                                        const tSel: Selection = {
                                          kind: 'table',
                                          conn,
                                          namespace,
                                          table: t.table,
                                        }
                                        // A leaf: its columns are in the details, not the tree.
                                        return (
                                          <TreeNode
                                            key={t.table}
                                            label={t.table}
                                            expanded={false}
                                            selected={selectionKey(selected) === selectionKey(tSel)}
                                            onSelect={() => choose(tSel)}
                                          />
                                        )
                                      })}
                                    </Loaded>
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
          <section className="list-card catalog-pane" aria-label="Details" ref={paneRef}>
            <Pane
              selected={selected}
              catalog={catalog}
              described={described}
              targets={targets}
              nameFilter={nameFilter.trim().toLowerCase()}
              clearFilter={() => setNameFilter('')}
              choose={chooseInPane}
              heading={paneHeading}
              refresh={refresh}
            />
          </section>
        </div>
      )}
    </div>
  )
}

// The level above the tables in the destinations' own words ("schemas", "containers"), joined
// when they differ.
function nsWord(catalog: ConnectorCatalogEntry[], groups: { connector: string }[] | null): string {
  const words = [
    ...new Set(
      (groups ?? []).map((g) => `${(namespaceLabel(catalog, g.connector) ?? 'Namespace').toLowerCase()}`),
    ),
  ]
  return words.length > 0 ? words.join(' or ') : 'schema'
}

// Up and Down move between the tree's buttons, as in a file tree; Tab still reaches them all.
// A level that is closing is only a picture (lib/useLeave): its buttons take no focus.
function moveFocus(e: KeyboardEvent<HTMLDivElement>) {
  if (e.key !== 'ArrowDown' && e.key !== 'ArrowUp') return
  const buttons = [...e.currentTarget.querySelectorAll<HTMLButtonElement>('button.tree-name')].filter(
    (button) => !button.closest('.leaving'),
  )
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
      {/* Grows open as an opened row does (index.css .tree-open), and closes as one does. */}
      {expanded && (
        <div className="tree-open" ref={leaving}>
          <ul className="tree">{children}</ul>
        </div>
      )}
    </li>
  )
}

// What is under an open node: a skeleton until it answers, its error, or its items.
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
    return (
      <li className="tree-note">
        <SkeletonBlock lines={2} />
      </li>
    )
  if (load.error)
    return (
      <li className="tree-note error small" role="alert">
        {load.error}
      </li>
    )
  if (load.data?.length === 0) return <li className="tree-note muted small">{empty}</li>
  return <>{children}</>
}

// The pane's toolbar: where the chosen level is, as a breadcrumb back up the tree (its last part
// the pane's heading), then a button that reads the level again.
function PaneBar({
  trail,
  title,
  name,
  mono,
  heading,
  onRefresh,
}: {
  trail: { label: string; mono?: boolean; open: () => void }[]
  title: string
  // The heading's name when the title alone is a part of it (a table, without its schema).
  name?: string
  mono?: boolean
  heading: RefObject<HTMLHeadingElement | null>
  onRefresh: () => void
}) {
  return (
    <div className="table-filters">
      <div className="crumbs">
        {trail.map((t) => (
          <span key={t.label} className="crumb-step">
            <button type="button" className={t.mono ? 'crumb mono' : 'crumb'} onClick={t.open}>
              {t.label}
            </button>
            <span className="crumb-sep" aria-hidden="true">
              /
            </span>
          </span>
        ))}
        <h2 ref={heading} tabIndex={-1} className={mono ? 'mono' : undefined} aria-label={name}>
          {title}
        </h2>
      </div>
      <div className="list-actions">
        <Tooltip text="Refresh">
          <button
            type="button"
            className="btn-icon"
            aria-label={`Refresh ${name ?? title}`}
            onClick={onRefresh}
          >
            <RefreshIcon />
          </button>
        </Tooltip>
      </div>
    </div>
  )
}

// One of the figures across the top of the pane: its name, its value, and a note under it.
function Pane({
  selected,
  catalog,
  described,
  targets,
  nameFilter,
  clearFilter,
  choose,
  heading,
  refresh,
}: {
  selected: Selection | null
  catalog: ConnectorCatalogEntry[]
  described: Record<string, Load<DestinationTableInfo>>
  targets: Record<string, Load<Targets>>
  nameFilter: string
  clearFilter: () => void
  choose: (s: Selection) => void
  // The pane's h2, whichever level it heads, for focus to land on when the level changes.
  heading: RefObject<HTMLHeadingElement | null>
  refresh: (s: Selection) => void
}) {
  if (selected === null)
    return (
      <div className="pane-empty">
        <h2>Choose a destination</h2>
        <p className="muted">
          Open a destination on the left to see the tables its pipelines write, then a table to see its
          columns.
        </p>
      </div>
    )
  const { conn } = selected
  const separator = catalog.find((c) => c.name === conn.connector)?.namespace?.separator ?? '.'
  const connStep = { label: conn.name, open: () => choose({ kind: 'connection', conn }) }
  const written = targets[conn.id]

  if (selected.kind === 'connection' || selected.kind === 'namespace') {
    const inNamespace = selected.kind === 'namespace'
    const all = (written?.data ?? []).filter(
      (t) => !inNamespace || (t.namespace ?? '') === selected.namespace,
    )
    const shown = all
      .filter((t) => t.table.toLowerCase().includes(nameFilter))
      .sort((a, b) =>
        placeText(a.namespace, a.table, separator).localeCompare(placeText(b.namespace, b.table, separator)),
      )
    const nsCount = new Set((written?.data ?? []).map((t) => t.namespace ?? '')).size
    return (
      <>
        <PaneBar
          trail={inNamespace ? [connStep] : []}
          title={inNamespace ? selected.namespace : conn.name}
          mono={inNamespace}
          heading={heading}
          onRefresh={() => refresh(selected)}
        />
        {inNamespace ? (
          <p className="list-help">
            {namespaceLabel(catalog, conn.connector) ?? 'Namespace'} on {conn.name}: the tables its pipelines
            write here.
          </p>
        ) : (
          <div className="figure-strip">
            <Figure name="Connector">{connectorName(catalog, conn.connector)}</Figure>
            {conn.server && (
              <Figure name="Server">
                <span className="mono">{conn.server}</span>
              </Figure>
            )}
            <Figure name={`${namespaceLabel(catalog, conn.connector) ?? 'Namespace'}s written`}>
              {written?.data ? (
                nsCount
              ) : written?.error ? (
                '—'
              ) : (
                <>
                  <span className="visually-hidden">Loading…</span>
                  <span className="skeleton" />
                </>
              )}
            </Figure>
          </div>
        )}
        {!conn.usable && (
          <p className="list-help">You don't have access to this connection, so its tables aren't read.</p>
        )}
        {written?.error && <ErrorText>{written.error}</ErrorText>}
        <h3 className="list-label">Tables Ferryman writes here</h3>
        <TableScroll>
          <table className="grid">
            <thead>
              <tr>
                <th className="grow">Table</th>
                <th>Pipeline</th>
              </tr>
            </thead>
            <tbody>
              {!written?.data && !written?.error && <SkeletonRows />}
              {written?.data && shown.length === 0 && (
                <EmptyRow
                  colSpan={2}
                  title={all.length === 0 ? 'No pipeline writes here' : 'No table with that in its name'}
                  clear={all.length > 0 ? { label: 'Show every table', onClick: clearFilter } : undefined}
                >
                  {all.length === 0 ? 'A pipeline that writes to this database shows here.' : undefined}
                </EmptyRow>
              )}
              {shown.map((t) => {
                const place = placeText(inNamespace ? null : t.namespace, t.table, separator)
                return (
                  <tr key={t.pipeline.id}>
                    <td className="grow" data-label="Table">
                      {conn.usable ? (
                        <button
                          type="button"
                          className="link mono"
                          onClick={() =>
                            choose({ kind: 'table', conn, namespace: t.namespace ?? '', table: t.table })
                          }
                        >
                          {place}
                        </button>
                      ) : (
                        <span className="mono">{place}</span>
                      )}
                    </td>
                    <td data-label="Pipeline">
                      <Link to={`/pipelines/${t.pipeline.id}`} className="link">
                        {t.pipeline.name}
                      </Link>
                    </td>
                  </tr>
                )
              })}
            </tbody>
          </table>
        </TableScroll>
        <ListFoot
          shown={shown.length}
          total={written?.data ? all.length : null}
          noun={['table Ferryman writes', 'tables Ferryman writes']}
        />
      </>
    )
  }

  const dLoad = described[tableKey(conn.id, selected.namespace, selected.table)]
  const info = dLoad?.data
  return (
    <>
      <PaneBar
        trail={[
          connStep,
          {
            label: selected.namespace,
            mono: true,
            open: () => choose({ kind: 'namespace', conn, namespace: selected.namespace }),
          },
        ]}
        title={selected.table}
        name={placeText(selected.namespace, selected.table, separator)}
        mono
        heading={heading}
        onRefresh={() => refresh(selected)}
      />
      {dLoad?.error && <ErrorText>{dLoad.error}</ErrorText>}
      {!info && !dLoad?.error && (
        <div className="pane-empty">
          <SkeletonBlock lines={6} />
        </div>
      )}
      {/* Keyed by the table and its pipeline: another table's pipeline starts afresh, and a slower
          answer for the last one can't land on it. So does a pipeline made again on the same table,
          found on Refresh: the one before it leaves none of its schema changes or its last run. */}
      {info && (
        <TableInfo
          key={`${tableKey(conn.id, selected.namespace, selected.table)}\u0000${info.pipeline.id}`}
          info={info}
          busy={dLoad?.asking === true}
        />
      )}
    </>
  )
}

// A table's figures across the pane (its pipeline's last run among them), its columns edge to
// edge, the latest schema changes its pipeline's runs made, and a foot with where that pipeline
// reads. A table its pipeline hasn't made yet says so.
function TableInfo({ info, busy }: { info: DestinationTableInfo; busy: boolean }) {
  const can = useCan()
  const id = info.pipeline.id
  const [pipeline, setPipeline] = useState<Pipeline | null>(null)
  const [error, setError] = useState<string | null>(null)
  // The history is a run's to show: asked for, and shown, only of someone who may see runs.
  const seesChanges = info.exists && can('runs:view')
  const [changes, setChanges] = useState<SchemaChangePage | null>(null)
  const [changesError, setChangesError] = useState<string | null>(null)
  // Read with each description of the table, a Refresh's too: a run since then changes its last
  // run as much as its rows. What it showed stays until the answer, and an older answer, or its
  // failure, never lands on a newer one.
  useEffect(() => {
    let current = true
    api
      .getPipeline(id)
      .then((p) => {
        if (!current) return
        setPipeline(p)
        setError(null)
      })
      .catch((e) => current && setError(loadFailed('the pipeline', e)))
    if (seesChanges)
      api
        .pipelineSchemaChanges(id, { limit: LATEST_CHANGES, offset: 0 })
        .then((p) => {
          if (!current) return
          setChanges(p)
          setChangesError(null)
        })
        .catch((e) => current && setChangesError(loadFailed('the schema changes', e)))
    return () => {
      current = false
    }
  }, [id, info, seesChanges])
  const run = pipeline?.last_run
  // More changes than the pane lists: the rest, and where the pipeline was created, are on its page.
  const cut = changes !== null && changes.total > changes.items.length
  return (
    <>
      <div className="figure-strip">
        {info.exists && (
          <Figure name="Rows" note={info.rows === null ? undefined : "the database's estimate"}>
            {info.rows === null ? 'Not known' : approxRows(info.rows)}
          </Figure>
        )}
        {info.bytes !== null && <Figure name="Size">{sizeText(info.bytes)}</Figure>}
        <Figure name="Pipeline">
          <Link to={`/pipelines/${info.pipeline.id}`} className="link">
            {info.pipeline.name}
          </Link>
        </Figure>
        {pipeline && (
          <Figure name="Last run" note={run ? shortWhen(run.completed_at ?? run.queued_at) : undefined}>
            {run ? <span className={statusClass(run.status)}>{statusLabel(run.status)}</span> : 'Never run'}
          </Figure>
        )}
        {error && (
          <div className="figure-wide">
            <ErrorText>{error}</ErrorText>
          </div>
        )}
      </div>
      {info.exists ? (
        <>
          <h3 className="list-label">Columns</h3>
          <TableScroll>
            <table className="grid col-table" aria-busy={busy || undefined}>
              <thead>
                <tr>
                  <th className="grow">Column</th>
                  <th>Type</th>
                  <th>Nulls</th>
                </tr>
              </thead>
              <tbody>
                {info.columns.map((c) => (
                  <tr key={c.name}>
                    <td className="grow mono">
                      {c.name} {info.key.includes(c.name) && <span className="tag word accent">Key</span>}
                    </td>
                    <td className="mono muted">{c.type}</td>
                    <td className={c.nullable ? undefined : 'muted'}>
                      {c.nullable ? 'Allowed' : 'Not allowed'}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </TableScroll>
          {seesChanges && (
            <>
              <h3 className="list-label">Schema changes</h3>
              {changesError && <ErrorText>{changesError}</ErrorText>}
              {cut && (
                <p className="list-help">
                  The latest {changes.items.length.toLocaleString('en-US')} of{' '}
                  {changes.total.toLocaleString('en-US')}.{' '}
                  <Link to={`/pipelines/${id}?view=schema`} className="link">
                    View all schema changes
                  </Link>
                </p>
              )}
              <SchemaChangeTable
                events={changes?.items ?? null}
                loading={listStatus(changes?.items ?? null, changesError) === 'loading'}
                busy={busy}
                createdAt={changes !== null && !cut ? (pipeline?.created_at ?? null) : null}
                run={(runId) => (
                  <Link to={`/pipelines/${id}?run=${runId}`} className="link">
                    View run
                  </Link>
                )}
              />
            </>
          )}
        </>
      ) : (
        <p className="list-help" role="status">
          Not made yet: its pipeline makes the table on its first run.
        </p>
      )}
      <div className="list-foot">
        {info.exists && (
          <span>
            {info.columns.length.toLocaleString('en-US')} {info.columns.length === 1 ? 'column' : 'columns'}
            {info.key.length > 0
              ? ` · key ${info.key.join(', ')}`
              : " · no primary key of its own: its pipeline's key is Ferryman's"}
          </span>
        )}
        {pipeline && (
          <span>
            Reads from {pipeline.source_connection_name ?? '—'} ·{' '}
            <span className="mono">
              {pipeline.reads_from ? writesToText(pipeline.reads_from) : pipeline.stream}
            </span>
          </span>
        )}
      </div>
    </>
  )
}
