import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { api, type Connection, type TestResult } from '../api/client'

export default function Connections() {
  const [connections, setConnections] = useState<Connection[]>([])
  const [tests, setTests] = useState<Record<string, TestResult | 'running'>>({})
  const [error, setError] = useState<string | null>(null)

  const load = () => {
    api.listConnections().then(setConnections).catch((e) => setError(String(e)))
  }
  useEffect(load, [])

  const runTest = async (id: string) => {
    setTests((t) => ({ ...t, [id]: 'running' }))
    try {
      const result = await api.testConnection(id)
      setTests((t) => ({ ...t, [id]: result }))
    } catch (e) {
      setTests((t) => ({ ...t, [id]: { ok: false, error: String(e) } }))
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
            const t = tests[c.id]
            return (
              <tr key={c.id}>
                <td>
                  <Link to={`/connections/${c.id}/edit`} className="link">
                    {c.name}
                  </Link>
                </td>
                <td><span className={c.role === 'source' ? 'tag accent' : 'tag'}>{c.role}</span></td>
                <td><span className="tag">{c.connector}</span></td>
                <td>
                  <div className="row-actions">
                    <button className="btn-ghost" onClick={() => void runTest(c.id)}>
                      Test
                    </button>
                    {t === 'running' && <span className="muted test-result">testing…</span>}
                    {t && t !== 'running' && (
                      <span className={t.ok ? 'ok test-result' : 'error test-result'}>
                        {t.ok ? '✓ connected' : `✕ ${t.error}`}
                      </span>
                    )}
                  </div>
                </td>
                <td>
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
