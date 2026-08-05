import { useEffect, useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { api, type Pipeline } from '../api/client'
import { statusLabel } from '../lib/runs'
import PipelineActions from '../components/PipelineActions'
import Wizard from '../wizard/Wizard'

function statusPill(status: string): string {
  const u = status.toUpperCase()
  if (u === 'ACTIVE' || u === 'ENABLED') return 'pill ok'
  if (u.includes('ERROR') || u === 'FAILED') return 'pill fail'
  if (u === 'PAUSED' || u === 'DISABLED' || u === 'ARCHIVED') return 'pill cancelled'
  return 'pill cancelled'
}

export default function Pipelines() {
  const navigate = useNavigate()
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
        <div className="titles">
          <h2>Pipelines</h2>
          <span className="subtitle">Configured data routes from source to destination.</span>
        </div>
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
            <th>Actions</th>
          </tr>
        </thead>
        <tbody>
          {pipelines.map((p) => (
            <tr
              key={p.id}
              className="clickable"
              onClick={() => navigate(`/pipelines/${p.id}`)}
            >
              <td>
                <Link to={`/pipelines/${p.id}`} className="link">
                  {p.name}
                </Link>
              </td>
              <td className="mono">{p.stream}</td>
              <td><span className="tag">{p.read_strategy}</span></td>
              <td><span className="tag">{p.write_mode}</span></td>
              <td><span className="tag">{p.schedule_type}</span></td>
              <td><span className={statusPill(p.status)}>{statusLabel(p.status)}</span></td>
              <td onClick={(e) => e.stopPropagation()}>
                <PipelineActions pipeline={p} onChanged={load} />
              </td>
            </tr>
          ))}
          {pipelines.length === 0 && (
            <tr>
              <td colSpan={7} className="empty">
                <span className="empty-t">No pipelines yet</span>
                Create one to start routing data.
              </td>
            </tr>
          )}
        </tbody>
      </table>
    </div>
  )
}
