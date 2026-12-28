import { useCallback, useEffect, useMemo, useState } from 'react'
import { useCan } from '../auth/permissions'
import { Link, useNavigate } from 'react-router-dom'
import { api, type Connection, type ConnectorCatalogEntry } from '../api/client'
import { useToast } from '../toast/ToastContext'
import { loadFailed } from '../lib/errors'
import DeleteButton from '../components/DeleteButton'
import { TestIcon } from '../components/TestIcons'
import ConnectionCheckDialog from '../components/ConnectionCheckDialog'
import Tooltip, { FullText } from '../components/Tooltip'
import ConfirmDialog from '../components/ConfirmDialog'
import ConnectorIcon from '../components/ConnectorIcon'
import { listStatus } from '../lib/listState'
import { connectorName, namespaceLabel } from '../lib/connectors'
import { useErrorSlots } from '../lib/errorSlots'
import { useLatestRequest } from '../lib/latest'
import EmptyRow from '../components/EmptyRow'
import ErrorText from '../components/ErrorText'
import NameFilter from '../components/NameFilter'
import { useListParams } from '../lib/listParams'
import { SkeletonRows } from '../components/Skeleton'
import RefreshButton from '../components/RefreshButton'
import ListFoot from '../components/ListFoot'
import { PlusIcon } from '../components/ActionIcons'
import ConnectionStateActions from '../components/ConnectionStateActions'
import { pipelineStatusClass, statusLabel } from '../lib/runs'
import TableScroll from '../components/TableScroll'

const ROLE_WORDS = { source: 'Source', destination: 'Destination' } as const
const ROLE_TONES = { source: 'tone-blue', destination: 'tone-violet' } as const

// The level above the tables, in each listed connector's own word ("Schema", "Container"), joined
// when they differ; a namespace left unset shows a dash, not the connector's default (#139).
const NAMESPACE_FALLBACK = 'Namespace'

const pipelineCount = (n: number) => (n === 1 ? '1 pipeline' : `${n.toLocaleString('en-US')} pipelines`)

export default function Connections() {
  const can = useCan()
  const canEdit = can('connections:update')
  // Which pipelines use each connection is the server's answer, given only to someone who may
  // see pipelines (#287).
  const showPipelines = can('pipelines:view')
  const url = useListParams()
  const nameFilter = url.get('name')
  const columns = showPipelines ? 7 : 6
  const navigate = useNavigate()
  const [connections, setConnections] = useState<Connection[] | null>(null)
  const [catalog, setCatalog] = useState<ConnectorCatalogEntry[]>([])
  // The connection whose test is open: the same checks its save was made behind (#288).
  const [testingConnection, setTestingConnection] = useState<Connection | null>(null)
  const [error, setErrorFor, errors] = useErrorSlots()
  const [pendingDelete, setPendingDelete] = useState<Connection | null>(null)
  const [deleteError, setDeleteError] = useState<string | null>(null)
  const [deleting, setDeleting] = useState(false)
  const toast = useToast()

  const beginRequest = useLatestRequest()
  const load = useCallback(() => {
    const isCurrent = beginRequest()
    return api
      .listConnections()
      .then((c) => {
        if (!isCurrent()) return
        setConnections(c)
        setErrorFor('connections', null)
      })
      .catch((e) => {
        if (isCurrent()) setErrorFor('connections', loadFailed('connections', e))
      })
  }, [beginRequest, setErrorFor])
  useEffect(() => {
    void load()
  }, [load])
  useEffect(() => {
    // Product names and namespace words: until it loads, a connector shows by its key.
    api
      .catalogConnectors()
      .then(setCatalog)
      .catch((e) => setErrorFor('catalog', loadFailed('the connector catalog', e)))
  }, [setErrorFor])

  const namespaceHeader = useMemo(() => {
    const labels = [
      ...new Set((connections ?? []).map((c) => namespaceLabel(catalog, c.connector)).filter((l) => l)),
    ]
    return labels.length ? labels.join(' / ') : NAMESPACE_FALLBACK
  }, [connections, catalog])

  const remove = async (c: Connection) => {
    setDeleting(true)
    try {
      setDeleteError(null)
      await api.deleteConnection(c.id)
      toast.success(`${c.name}: deleted`)
      setPendingDelete(null)
      load()
    } catch (e) {
      // Kept in the dialog, as a pipeline delete's: a connection in use is refused (409).
      setDeleteError(e instanceof Error ? e.message : 'Delete failed')
    } finally {
      setDeleting(false)
    }
  }

  const shown = (connections ?? []).filter((c) =>
    c.name.toLowerCase().includes(nameFilter.trim().toLowerCase()),
  )
  return (
    <div>
      <div className="page-head">
        <div className="titles">
          <h1>Connections</h1>
          <span className="subtitle">Reusable source and destination credentials.</span>
        </div>
      </div>
      {error && <ErrorText>{error}</ErrorText>}

      <div className="list-card">
        <div className="table-filters">
          <div className="list-lead">
            <RefreshButton what="connections" onRefresh={load} />
          </div>
          <div className="list-actions">
            <NameFilter
              ariaLabel="Filter connections by name"
              value={nameFilter}
              onChange={(v) => url.set({ name: v })}
            />
            {can('connections:create') && (
              <Link to="/connections/new" className="btn">
                <PlusIcon />
                New connection
              </Link>
            )}
          </div>
        </div>
        <TableScroll>
          <table className="grid">
            <thead>
              <tr>
                <th className="grow">Name</th>
                <th>Role</th>
                <th>Connector</th>
                <th>Server</th>
                <th>{namespaceHeader}</th>
                {showPipelines && <th className="num">Pipelines</th>}
                <th className="actions-cell" />
              </tr>
            </thead>
            <tbody>
              {shown.map((c) => {
                // A restricted connection the user may not use is listed, but not editable or testable.
                const editable = canEdit && c.usable
                return (
                  <tr
                    key={c.id}
                    className={editable ? 'clickable' : undefined}
                    onClick={
                      editable
                        ? (e) => {
                            // A click on the name link navigates by itself; the row must not push it again.
                            if (!(e.target as HTMLElement).closest('a')) navigate(`/connections/${c.id}/edit`)
                          }
                        : undefined
                    }
                  >
                    <td className="grow">
                      <span className="name-cell tagged">
                        <ConnectorIcon connector={c.connector} />
                        <FullText text={c.name}>
                          {editable ? (
                            <Link to={`/connections/${c.id}/edit`} className="link">
                              {c.name}
                            </Link>
                          ) : (
                            <span className="name-text">{c.name}</span>
                          )}
                        </FullText>
                        {c.status && c.status !== 'ACTIVE' && (
                          <span className={pipelineStatusClass(c.status)}>{statusLabel(c.status)}</span>
                        )}
                        {c.access_teams !== null && (
                          <span className="tag word restricted-tag">Restricted</span>
                        )}
                        {c.max_concurrent_runs != null && (
                          <span className="tag word">
                            At most {c.max_concurrent_runs.toLocaleString('en-US')} at once
                          </span>
                        )}
                      </span>
                    </td>
                    <td data-label="Role">
                      <span className="role-tags">
                        {/* A hue per role, neither a status color nor the accent. */}
                        {c.roles.map((r) => (
                          <span key={r} className={`tag word ${ROLE_TONES[r]}`}>
                            {ROLE_WORDS[r]}
                          </span>
                        ))}
                      </span>
                    </td>
                    <td data-label="Connector">
                      <span className="tag word tone-sand">{connectorName(catalog, c.connector)}</span>
                    </td>
                    <td className="mono" data-label="Server">
                      <FullText text={c.server ?? '—'}>
                        <span className="cap">{c.server ?? '—'}</span>
                      </FullText>
                    </td>
                    <td
                      className="mono"
                      data-label={namespaceLabel(catalog, c.connector) ?? NAMESPACE_FALLBACK}
                    >
                      <FullText text={c.namespace ?? '—'}>
                        <span className="cap">{c.namespace ?? '—'}</span>
                      </FullText>
                    </td>
                    {showPipelines && (
                      <td className="num" data-label="Pipelines">
                        {c.pipelines && c.pipelines.length > 0 ? (
                          <Link
                            to={`/pipelines?connection=${c.id}`}
                            className="link"
                            aria-label={`${pipelineCount(c.pipelines.length)} use ${c.name}`}
                          >
                            {c.pipelines.length.toLocaleString('en-US')}
                          </Link>
                        ) : (
                          (c.pipelines?.length ?? '—')
                        )}
                      </td>
                    )}
                    <td className="actions-cell" onClick={(e) => e.stopPropagation()}>
                      <div className="row-actions">
                        {can('connections:test') && c.usable && (
                          <Tooltip text="Test connection">
                            <button
                              className="btn-icon act-test"
                              aria-label={`Test ${c.name}`}
                              onClick={() => setTestingConnection(c)}
                            >
                              <TestIcon />
                            </button>
                          </Tooltip>
                        )}
                        {canEdit && c.usable && <ConnectionStateActions connection={c} onChanged={load} />}
                        {can('connections:delete') && c.usable && (
                          <DeleteButton
                            label={`Delete ${c.name}`}
                            title="Delete connection"
                            // In use: said on the button, which then opens nothing. A null
                            // `pipelines` wasn't looked up, so the dialog and the server decide.
                            reason={
                              c.pipelines && c.pipelines.length > 0
                                ? `In use by ${pipelineCount(c.pipelines.length)}: ${c.pipelines.map((p) => p.name).join(', ')}`
                                : null
                            }
                            onClick={() => {
                              setDeleteError(null)
                              setPendingDelete(c)
                            }}
                          />
                        )}
                      </div>
                    </td>
                  </tr>
                )
              })}
              {listStatus(connections, errors.connections ?? null) === 'loading' && <SkeletonRows />}
              {connections && connections.length > 0 && shown.length === 0 && (
                <EmptyRow
                  colSpan={columns}
                  title={`No connections match “${nameFilter}”`}
                  clear={{ label: 'Clear filter', onClick: () => url.set({ name: null }) }}
                />
              )}
              {listStatus(connections, errors.connections ?? null) === 'empty' && (
                <EmptyRow colSpan={columns} title="No connections yet">
                  Add a source or destination to get started.
                </EmptyRow>
              )}
            </tbody>
          </table>
        </TableScroll>
        <ListFoot
          shown={shown.length}
          total={connections?.length ?? null}
          noun={['connection', 'connections']}
        />
      </div>
      {/* Said once under the table: a tag can't take focus, so a tip on it reached only the mouse. */}
      {(connections ?? []).some((c) => c.access_teams !== null) && (
        <p className="muted small">
          Restricted: only admins and the teams chosen for it can use the connection, or change or run its
          pipelines.
        </p>
      )}
      {(connections ?? []).some((c) => c.max_concurrent_runs != null) && (
        <p className="muted small">At most N at once: the most runs that use the connection at one time.</p>
      )}

      {testingConnection && (
        <ConnectionCheckDialog
          title={`Test ${testingConnection.name}`}
          readOnly
          check={() => api.testConnection(testingConnection.id)}
          onCancel={() => setTestingConnection(null)}
        />
      )}
      {pendingDelete && (
        <ConfirmDialog
          title="Delete connection"
          body={
            pendingDelete.pipelines ? (
              <>
                <strong>{pendingDelete.name}</strong> will be removed. No pipeline uses it.
              </>
            ) : (
              <>
                <strong>{pendingDelete.name}</strong> will be removed. A connection in use by a pipeline can't
                be deleted; delete those pipelines first.
              </>
            )
          }
          busy={deleting}
          error={deleteError}
          onConfirm={() => void remove(pendingDelete)}
          onCancel={() => setPendingDelete(null)}
        />
      )}
    </div>
  )
}
