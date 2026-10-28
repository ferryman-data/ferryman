import { useEffect, useState } from 'react'
import { useCan } from '../auth/permissions'
import { Link, useNavigate } from 'react-router-dom'
import { api, type Connection } from '../api/client'
import { useToast } from '../toast/ToastContext'
import { loadFailed } from '../lib/errors'
import DeleteButton from '../components/DeleteButton'
import { SpinnerIcon, TestIcon } from '../components/TestIcons'
import Tooltip, { FullText } from '../components/Tooltip'
import ConfirmDialog from '../components/ConfirmDialog'
import ConnectorIcon from '../components/ConnectorIcon'
import { listStatus } from '../lib/listState'

// Postgres stores the host as `host`, Azure SQL as `server`.
const serverOf = (config: Record<string, unknown>) => String(config.host ?? config.server ?? '—')

// The connector supplies a default schema (public / dbo) when unset, but that default
// isn't stored on the connection — so show what's configured rather than inventing one.
const schemaOf = (config: Record<string, unknown>) => String(config.schema ?? '—')

export default function Connections() {
  const can = useCan()
  const canEdit = can('connections:update')
  const navigate = useNavigate()
  const [connections, setConnections] = useState<Connection[] | null>(null)
  // Only in-flight ids — the pass/fail outcome is reported as a toast.
  const [testing, setTesting] = useState<Set<string>>(new Set())
  const [error, setError] = useState<string | null>(null)
  const [pendingDelete, setPendingDelete] = useState<Connection | null>(null)
  const [deleteError, setDeleteError] = useState<string | null>(null)
  const [deleting, setDeleting] = useState(false)
  const toast = useToast()

  const setTestingFor = (id: string, on: boolean) =>
    setTesting((prev) => {
      const next = new Set(prev)
      if (on) next.add(id)
      else next.delete(id)
      return next
    })

  const load = () => {
    api
      .listConnections()
      .then((c) => {
        setConnections(c)
        setError(null)
      })
      .catch((e) => setError(loadFailed('connections', e)))
  }
  useEffect(load, [])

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

  return (
    <div>
      <div className="page-head">
        <div className="titles">
          <h1>Connections</h1>
          <span className="subtitle">Reusable source and destination credentials.</span>
        </div>
        {can('connections:create') && (
          <Link to="/connections/new" className="btn">
            + New connection
          </Link>
        )}
      </div>
      {error && <p className="error">{error}</p>}

      <div className="table-scroll">
        <table className="grid">
          <thead>
            <tr>
              <th className="grow">Name</th>
              <th>Role</th>
              <th>Connector</th>
              <th>Server</th>
              <th>Schema</th>
              <th className="actions-cell" />
            </tr>
          </thead>
          <tbody>
            {(connections ?? []).map((c) => {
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
                    <span className="name-cell">
                      <ConnectorIcon connector={c.connector} />
                      {editable ? (
                        <Link to={`/connections/${c.id}/edit`} className="link">
                          {c.name}
                        </Link>
                      ) : (
                        c.name
                      )}
                      {c.access_roles !== null && <span className="tag restricted-tag">Restricted</span>}
                    </span>
                  </td>
                  <td data-label="Role">
                    <span className="role-tags">
                      {c.roles.map((r) => (
                        <span key={r} className={r === 'source' ? 'tag accent' : 'tag'}>
                          {r}
                        </span>
                      ))}
                    </span>
                  </td>
                  <td data-label="Connector">
                    <span className="tag">{c.connector}</span>
                  </td>
                  <td className="mono" data-label="Server">
                    <FullText text={serverOf(c.config)}>
                      <span className="cap">{serverOf(c.config)}</span>
                    </FullText>
                  </td>
                  <td className="mono" data-label="Schema">
                    <FullText text={schemaOf(c.config)}>
                      <span className="cap">{schemaOf(c.config)}</span>
                    </FullText>
                  </td>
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
                      {can('connections:delete') && c.usable && (
                        <DeleteButton
                          label={`Delete ${c.name}`}
                          title="Delete connection"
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
            {listStatus(connections, error) === 'loading' && (
              <tr>
                <td colSpan={6} className="muted">
                  Loading…
                </td>
              </tr>
            )}
            {listStatus(connections, error) === 'empty' && (
              <tr>
                <td colSpan={6} className="empty">
                  <span className="empty-t">No connections yet</span>
                  Add a source or destination to get started.
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </div>
      {/* Said once under the table: a tag can't take focus, so a tip on it reached only the mouse. */}
      {(connections ?? []).some((c) => c.access_roles !== null) && (
        <p className="muted small">
          Restricted: only admins and the roles chosen for it can use the connection.
        </p>
      )}

      {pendingDelete && (
        <ConfirmDialog
          title="Delete connection"
          body={
            <>
              <strong>{pendingDelete.name}</strong> will be removed. A connection in use by a pipeline can't
              be deleted; delete or repoint those pipelines first.
            </>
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
