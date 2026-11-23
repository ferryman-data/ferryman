import { useCallback, useEffect, useMemo, useState } from 'react'
import { useCan } from '../auth/permissions'
import { Link, useNavigate } from 'react-router-dom'
import { api, type Connection, type ConnectorCatalogEntry } from '../api/client'
import { useToast } from '../toast/ToastContext'
import { loadFailed } from '../lib/errors'
import DeleteButton from '../components/DeleteButton'
import { SpinnerIcon, TestIcon } from '../components/TestIcons'
import Tooltip, { FullText } from '../components/Tooltip'
import ConfirmDialog from '../components/ConfirmDialog'
import ConnectorIcon from '../components/ConnectorIcon'
import { listStatus } from '../lib/listState'
import { connectorName, namespaceLabel } from '../lib/connectors'
import { useErrorSlots } from '../lib/errorSlots'
import EmptyRow from '../components/EmptyRow'
import ErrorText from '../components/ErrorText'
import NameFilter from '../components/NameFilter'
import { useListParams } from '../lib/listParams'
import { SkeletonRows } from '../components/Skeleton'
import RefreshButton from '../components/RefreshButton'
import ListFoot from '../components/ListFoot'
import { DisableIcon, EnableIcon, PauseIcon, PlusIcon, ResumeIcon } from '../components/ActionIcons'
import { pipelineStatusClass, statusLabel } from '../lib/runs'

const ROLE_WORDS = { source: 'Source', destination: 'Destination' } as const

// The level above the tables, in each listed connector's own word ("Schema", "Container"), joined
// when they differ; a namespace left unset shows a dash, not the connector's default (#139).
const NAMESPACE_FALLBACK = 'Namespace'

const pipelineCount = (n: number) => (n === 1 ? '1 pipeline' : `${n.toLocaleString('en-US')} pipelines`)

type StateAction = 'pause' | 'resume' | 'disable' | 'enable'

const STATE_ACTIONS: Record<StateAction, { title: string; done: string }> = {
  pause: { title: 'Pause connection', done: 'paused' },
  resume: { title: 'Resume connection', done: 'resumed' },
  disable: { title: 'Disable connection', done: 'disabled' },
  enable: { title: 'Enable connection', done: 'enabled' },
}

// What a change of a connection's state does, said before it is made (#484). Its pipelines keep
// their own status throughout: one paused or disabled itself stays so when the connection is back.
function stateBody(c: Connection, action: StateAction) {
  const using =
    c.pipelines == null
      ? null
      : c.pipelines.length === 1
        ? '1 pipeline uses it.'
        : `${c.pipelines.length.toLocaleString('en-US')} pipelines use it.`
  if (action === 'pause' || action === 'disable')
    return (
      <>
        Nothing will run through <strong>{c.name}</strong> until it is{' '}
        {action === 'pause' ? 'resumed' : 'enabled'}
        {action === 'disable' && ', and no pipeline can be created on it'}. Runs in progress finish, and
        queued runs wait. {using}
      </>
    )
  return (
    <>
      Runs go through <strong>{c.name}</strong> again. Pipelines that are due are queued at once
      {c.max_concurrent_runs != null
        ? `, and start at most ${c.max_concurrent_runs.toLocaleString('en-US')} at a time`
        : ''}
      . A pipeline that was paused or disabled itself stays as it is. {using}
    </>
  )
}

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
  // Only in-flight ids — the pass/fail outcome is reported as a toast.
  const [testing, setTesting] = useState<Set<string>>(new Set())
  const [error, setErrorFor, errors] = useErrorSlots()
  const [pendingDelete, setPendingDelete] = useState<Connection | null>(null)
  const [deleteError, setDeleteError] = useState<string | null>(null)
  const [deleting, setDeleting] = useState(false)
  // The change of state a person asked for and has yet to confirm (#484).
  const [pendingState, setPendingState] = useState<{ connection: Connection; action: StateAction } | null>(
    null,
  )
  const [stateError, setStateError] = useState<string | null>(null)
  const [changingState, setChangingState] = useState(false)
  const toast = useToast()

  const setTestingFor = (id: string, on: boolean) =>
    setTesting((prev) => {
      const next = new Set(prev)
      if (on) next.add(id)
      else next.delete(id)
      return next
    })

  const load = useCallback(() => {
    return api
      .listConnections()
      .then((c) => {
        setConnections(c)
        setErrorFor('connections', null)
      })
      .catch((e) => setErrorFor('connections', loadFailed('connections', e)))
  }, [setErrorFor])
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

  const runTest = async (id: string, name: string) => {
    setTestingFor(id, true)
    try {
      const result = await api.testConnection(id)
      if (result.ok) toast.success(`${name}: connected`)
      else toast.error(`${name}: ${result.error}`)
    } catch (e) {
      toast.error(`${name}: ${e instanceof Error ? e.message : String(e)}`)
    } finally {
      setTestingFor(id, false)
    }
  }

  const changeState = async (c: Connection, action: StateAction) => {
    setChangingState(true)
    setStateError(null)
    try {
      await api.setConnectionStatus(c.id, action)
      toast.success(`${c.name}: ${STATE_ACTIONS[action].done}`)
      setPendingState(null)
      load()
    } catch (e) {
      setStateError(e instanceof Error ? e.message : String(e))
    } finally {
      setChangingState(false)
    }
  }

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
          <NameFilter
            ariaLabel="Filter connections by name"
            value={nameFilter}
            onChange={(v) => url.set({ name: v })}
          />
          <div className="list-actions">
            <RefreshButton what="connections" onRefresh={load} />
            {can('connections:create') && (
              <Link to="/connections/new" className="btn">
                <PlusIcon />
                New connection
              </Link>
            )}
          </div>
        </div>
        <div className="table-scroll">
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
                const isTesting = testing.has(c.id)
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
                        {c.access_roles !== null && (
                          <span className="tag word restricted-tag">Restricted</span>
                        )}
                        {c.max_concurrent_runs != null && (
                          <span className="tag word restricted-tag">
                            At most {c.max_concurrent_runs.toLocaleString('en-US')} at once
                          </span>
                        )}
                      </span>
                    </td>
                    <td data-label="Role">
                      <span className="role-tags">
                        {/* One neutral style: the two roles are equal, and lime is for signal only. */}
                        {c.roles.map((r) => (
                          <span key={r} className="tag word">
                            {ROLE_WORDS[r]}
                          </span>
                        ))}
                      </span>
                    </td>
                    <td data-label="Connector">
                      <span className="tag word">{connectorName(catalog, c.connector)}</span>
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
                          <Tooltip text={isTesting ? 'Testing…' : 'Test connection'}>
                            <button
                              className={isTesting ? 'btn-icon act-test busy' : 'btn-icon act-test'}
                              disabled={isTesting}
                              aria-busy={isTesting}
                              aria-label={`Test ${c.name}`}
                              onClick={() => void runTest(c.id, c.name)}
                            >
                              {isTesting ? <SpinnerIcon /> : <TestIcon />}
                            </button>
                          </Tooltip>
                        )}
                        {canEdit && c.usable && (
                          <>
                            {/* Whoever may edit it: using it, or operating its pipelines, is not
                                enough. A disabled connection is enabled, never paused or resumed. */}
                            {c.status !== 'DISABLED' && (
                              <Tooltip
                                text={c.status === 'PAUSED' ? 'Resume connection' : 'Pause connection'}
                              >
                                <button
                                  type="button"
                                  className={
                                    c.status === 'PAUSED' ? 'btn-icon act-resume' : 'btn-icon act-pause'
                                  }
                                  aria-label={`${c.status === 'PAUSED' ? 'Resume' : 'Pause'} ${c.name}`}
                                  onClick={() => {
                                    setStateError(null)
                                    setPendingState({
                                      connection: c,
                                      action: c.status === 'PAUSED' ? 'resume' : 'pause',
                                    })
                                  }}
                                >
                                  {c.status === 'PAUSED' ? <ResumeIcon /> : <PauseIcon />}
                                </button>
                              </Tooltip>
                            )}
                            <Tooltip
                              text={c.status === 'DISABLED' ? 'Enable connection' : 'Disable connection'}
                            >
                              <button
                                type="button"
                                className={
                                  c.status === 'DISABLED' ? 'btn-icon act-enable' : 'btn-icon act-disable'
                                }
                                aria-label={`${c.status === 'DISABLED' ? 'Enable' : 'Disable'} ${c.name}`}
                                onClick={() => {
                                  setStateError(null)
                                  setPendingState({
                                    connection: c,
                                    action: c.status === 'DISABLED' ? 'enable' : 'disable',
                                  })
                                }}
                              >
                                {c.status === 'DISABLED' ? <EnableIcon /> : <DisableIcon />}
                              </button>
                            </Tooltip>
                          </>
                        )}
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
        </div>
        <ListFoot
          shown={shown.length}
          total={connections?.length ?? null}
          noun={['connection', 'connections']}
        />
      </div>
      {/* Said once under the table: a tag can't take focus, so a tip on it reached only the mouse. */}
      {(connections ?? []).some((c) => c.access_roles !== null) && (
        <p className="muted small">
          Restricted: only admins and the roles chosen for it can use the connection.
        </p>
      )}
      {(connections ?? []).some((c) => c.max_concurrent_runs != null) && (
        <p className="muted small">At most N at once: the most runs that use the connection at one time.</p>
      )}

      {pendingState && (
        <ConfirmDialog
          title={STATE_ACTIONS[pendingState.action].title}
          body={stateBody(pendingState.connection, pendingState.action)}
          confirmLabel={STATE_ACTIONS[pendingState.action].title}
          danger={pendingState.action === 'pause' || pendingState.action === 'disable'}
          busy={changingState}
          error={stateError}
          onConfirm={() => void changeState(pendingState.connection, pendingState.action)}
          onCancel={() => setPendingState(null)}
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
