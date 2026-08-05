import { useEffect, useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { api, type Connection } from '../api/client'
import { useToast } from '../toast/ToastContext'

export default function Connections() {
  const navigate = useNavigate()
  const [connections, setConnections] = useState<Connection[]>([])
  // Only in-flight ids — the pass/fail outcome is reported as a toast.
  const [testing, setTesting] = useState<Set<string>>(new Set())
  const [error, setError] = useState<string | null>(null)
  const toast = useToast()

  const setTestingFor = (id: string, on: boolean) =>
    setTesting((prev) => {
      const next = new Set(prev)
      if (on) next.add(id)
      else next.delete(id)
      return next
    })

  const load = () => {
    api.listConnections().then(setConnections).catch((e) => setError(String(e)))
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

  const remove = async (id: string, name: string) => {
    if (!window.confirm(`Delete connection "${name}"? This cannot be undone.`)) return
    await api.deleteConnection(id)
    load()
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

      <table className="grid">
        <thead>
          <tr>
            <th>Name</th>
            <th>Role</th>
            <th>Connector</th>
            <th>Test</th>
            <th />
          </tr>
        </thead>
        <tbody>
          {connections.map((c) => {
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
                <td onClick={(e) => e.stopPropagation()}>
                  <div className="row-actions">
                    <button
                      className="btn-ghost"
                      disabled={isTesting}
                      onClick={() => void runTest(c.id, c.name)}
                    >
                      Test
                    </button>
                    {isTesting && <span className="muted test-result">testing…</span>}
                  </div>
                </td>
                <td onClick={(e) => e.stopPropagation()}>
                  <button className="danger-link" onClick={() => void remove(c.id, c.name)}>
                    Delete
                  </button>
                </td>
              </tr>
            )
          })}
          {connections.length === 0 && (
            <tr>
              <td colSpan={5} className="empty">
                <span className="empty-t">No connections yet</span>
                Add a source or destination to get started.
              </td>
            </tr>
          )}
        </tbody>
      </table>
    </div>
  )
}
