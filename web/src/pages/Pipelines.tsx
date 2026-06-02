import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { api, type Pipeline } from '../api/client'
import Wizard from '../wizard/Wizard'

export default function Pipelines() {
  const [pipelines, setPipelines] = useState<Pipeline[]>([])
  const [creating, setCreating] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const load = () => {
    api.listPipelines().then(setPipelines).catch((e) => setError(String(e)))
  }
  useEffect(load, [])

  if (creating) {
    return (
      <div>
        <div className="page-head">
          <h2>New pipeline</h2>
        </div>
        <Wizard
          onDone={() => {
            setCreating(false)
            load()
          }}
          onCancel={() => setCreating(false)}
        />
      </div>
    )
  }

  return (
    <div>
      <div className="page-head">
        <h2>Pipelines</h2>
        <button onClick={() => setCreating(true)}>+ New pipeline</button>
      </div>
      {error && <p className="error">{error}</p>}
      <table className="grid">
        <thead>
          <tr>
            <th>Name</th>
            <th>Stream</th>
            <th>Read</th>
            <th>Write</th>
            <th>Schedule</th>
            <th>Status</th>
          </tr>
        </thead>
        <tbody>
          {pipelines.map((p) => (
            <tr key={p.id}>
              <td className="mono">
                <Link to={`/pipelines/${p.id}`} className="link">
                  {p.name}
                </Link>
              </td>
              <td className="mono">{p.stream}</td>
              <td>{p.read_strategy}</td>
              <td>{p.write_mode}</td>
              <td>{p.schedule_type}</td>
              <td>{p.status}</td>
            </tr>
          ))}
          {pipelines.length === 0 && (
            <tr>
              <td colSpan={6} className="muted">
                No pipelines yet.
              </td>
            </tr>
          )}
        </tbody>
      </table>
    </div>
  )
}
