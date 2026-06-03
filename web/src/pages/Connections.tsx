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

  const remove = async (id: string) => {
    await api.deleteConnection(id)
    load()
  }

  return (
    <div>
      <div className="page-head">
        <h2>Connections</h2>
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
                <td className="mono">{c.name}</td>
                <td>{c.role}</td>
                <td>{c.connector}</td>
                <td>
                  <button className="link" onClick={() => void runTest(c.id)}>
                    Test
                  </button>{' '}
                  {t === 'running' && <span className="muted">testing…</span>}
                  {t && t !== 'running' && (
                    <span className={t.ok ? 'ok' : 'error'}>
                      {t.ok ? '✓ ok' : `✕ ${t.error}`}
                    </span>
                  )}
                </td>
                <td>
                  <button className="link" onClick={() => void remove(c.id)}>
                    Delete
                  </button>
                </td>
              </tr>
            )
          })}
          {connections.length === 0 && (
            <tr>
              <td colSpan={5} className="muted">
                No connections yet.
              </td>
            </tr>
          )}
        </tbody>
      </table>
    </div>
  )
}
