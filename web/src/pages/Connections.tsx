import { useEffect, useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { api, type Connection } from '../api/client'
import { useToast } from '../toast/ToastContext'
import { loadFailed } from '../lib/errors'
import ConfirmDialog from '../components/ConfirmDialog'
import { listStatus } from '../lib/listState'

// Postgres stores the host as `host`, Azure SQL as `server`.
const serverOf = (config: Record<string, unknown>) =>
  String(config.host ?? config.server ?? '—')

// The connector supplies a default schema (public / dbo) when unset, but that default
// isn't stored on the connection — so show what's configured rather than inventing one.
const schemaOf = (config: Record<string, unknown>) => String(config.schema ?? '—')

const TestIcon = () => (
  <svg viewBox="0 0 24 24" aria-hidden="true">
    <path d="M3 12h4l3-7 4 14 3-7h4" />
  </svg>
)

// Dasharray leaves a gap so the rotation is visible on a plain circle.
const SpinnerIcon = () => (
  <svg viewBox="0 0 24 24" className="spinner" aria-hidden="true">
    <circle cx="12" cy="12" r="8.5" strokeDasharray="40 18" />
  </svg>
)

const DeleteIcon = () => (
  <svg viewBox="0 0 24 24" aria-hidden="true">
    <path d="M4 7h16M10 7V4.5h4V7M6.5 7l1 12.5h9L17.5 7" />
  </svg>
)

export default function Connections() {
  const navigate = useNavigate()
  const [connections, setConnections] = useState<Connection[] | null>(null)
  // Only in-flight ids — the pass/fail outcome is reported as a toast.
  const [testing, setTesting] = useState<Set<string>>(new Set())
  const [error, setError] = useState<string | null>(null)
  const [pendingDelete, setPendingDelete] = useState<Connection | null>(null)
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
    api.listConnections().then(setConnections).catch((e) => setError(loadFailed('connections', e)))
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
      await api.deleteConnection(c.id)
      toast.success(`${c.name}: deleted`)
      setPendingDelete(null)
      load()
    } catch (e) {
      toast.error(`${c.name}: ${e instanceof Error ? e.message : 'Delete failed'}`)
    } finally {
      setDeleting(false)
    }
  }

  return (
    <div>
      <div className="page-head">
        <div className="titles">
          <h2>Connections</h2>
          <span className="subtitle">Reusable source and destination credentials.</span>
        </div>
        <Link to="/connections/new" className="btn">
          + New connection
        </Link>
      </div>
      {error && <p className="error">{error}</p>}

      <div className="table-scroll">
        <table className="grid">
          <thead>
            <tr>
              <th>Name</th>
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
              return (
                <tr
                  key={c.id}
                  className="clickable"
                  onClick={() => navigate(`/connections/${c.id}/edit`)}
                >
                  <td>
                    <Link to={`/connections/${c.id}/edit`} className="link">
                      {c.name}
                    </Link>
                  </td>
                  <td><span className={c.role === 'source' ? 'tag accent' : 'tag'}>{c.role}</span></td>
                  <td><span className="tag">{c.connector}</span></td>
                  <td className="mono">{serverOf(c.config)}</td>
                  <td className="mono">{schemaOf(c.config)}</td>
                  <td className="actions-cell" onClick={(e) => e.stopPropagation()}>
                    <div className="row-actions">
                      <button
                        className={isTesting ? 'btn-icon busy' : 'btn-icon'}
                        disabled={isTesting}
                        aria-busy={isTesting}
                        aria-label={`Test ${c.name}`}
                        title={isTesting ? 'Testing…' : 'Test connection'}
                        onClick={() => void runTest(c.id, c.name)}
                      >
                        {isTesting ? <SpinnerIcon /> : <TestIcon />}
                      </button>
                      <button
                        className="btn-icon danger"
                        aria-label={`Delete ${c.name}`}
                        title="Delete connection"
                        onClick={() => setPendingDelete(c)}
                      >
                        <DeleteIcon />
                      </button>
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

      {pendingDelete && (
        <ConfirmDialog
          title="Delete connection"
          body={
            <>
              <strong>{pendingDelete.name}</strong> will be removed. A connection in use by a
              pipeline can't be deleted; delete or repoint those pipelines first.
            </>
          }
          busy={deleting}
          onConfirm={() => void remove(pendingDelete)}
          onCancel={() => setPendingDelete(null)}
        />
      )}
    </div>
  )
}
